<#
.SYNOPSIS
    Phase 0 probe for the DMX Inventory app: checks the Splunk Data Management
    Service (DMX) API on a Splunk Cloud search head, downloads its OpenAPI
    document and saves sample pipeline and destination responses.

.DESCRIPTION
    Read-only. Makes only GET requests, even though the documented
    capabilities also allow writes. Checks, in order:
      1. Connectivity, token, Splunk Cloud version   GET /services/server/info
      2. Token user, roles, documented capabilities  GET /services/authentication/current-context
      3. Data Management app version                 GET /services/apps/local/<App>
      4. OpenAPI document and its GET operations     GET /servicesNS/<user>/<App>/openapi/v1
      5. Each list operation (pipelines, destinations):
         - response shape: would the app's parser recognise it?
         - pagination: does offset/count work?
         - ID, modified-time, runtime (INGEST/EDGE) and SPL2 fields
         then the detail and status operations for the first object.

    URL structure (Splunk documentation):
      https://<search head>:8089/servicesNS/<user>/dmx/v1/data/<resource>
    <user> must be the user the token authenticates as; the probe reads it
    from current-context unless you pass -User.

    Run it against the search head that serves the Data Management APIs app.
    If ES and ad hoc search heads share indexers, check which one exposes the
    tenant you want.

    Writes to tests/fixtures/live/ (git-ignored):
      openapi.json or .yaml       the stack's OpenAPI document, as returned
      <name>.json                 raw responses; MAY CONTAIN SECRETS, don't share
      <name>.scrubbed.json        same with credential-like values redacted
      summary.json                the results, machine-readable

    Works in Windows PowerShell 5.1 and PowerShell 7+.

.PARAMETER Stack
    Stack or search head name (mystack -> mystack.splunkcloud.com) or a full
    host name. Defaults to $env:SPLUNK_STACK.

.PARAMETER BaseUrl
    Full management URL, e.g. https://mystack.splunkcloud.com:8089.
    Overrides -Stack.

.PARAMETER User
    Splunk user context for servicesNS/<user>/dmx. Defaults to the user the
    token authenticates as.

.PARAMETER App
    Data Management app namespace. Default: dmx.

.PARAMETER DataPrefix
    Resource prefix under the app. Default: /v1/data. Ignored when the OpenAPI
    paths already start with /v1/.

.PARAMETER Resources
    List resources to call (e.g. pipelines, destinations) instead of the ones
    found in the OpenAPI document.

.PARAMETER SkipOpenApi
    Don't download the OpenAPI document; call -Resources (default pipelines,
    destinations) directly.

.PARAMETER Token
    Token. Defaults to $env:SPLUNK_TOKEN; if neither is set you're prompted
    (input hidden). Prefer the prompt or the environment variable so the token
    doesn't end up in your shell history.

.PARAMETER AuthScheme
    Bearer (authentication token, default and documented) or Splunk (session key).

.EXAMPLE
    $env:SPLUNK_STACK = 'mystack'
    .\scripts\phase0_probe.ps1

.EXAMPLE
    .\scripts\phase0_probe.ps1 -Stack es-mystack.splunkcloud.com -PageSize 5

.NOTES
    Your public IP must be on the stack's ACS allow list for search-api
    (management port 8089). TLS certificates are verified; there is no option
    to skip that.
    Exit code: 0 if the user resolved and every list operation returned 200
    with a recognised shape, 1 otherwise.
#>
[CmdletBinding()]
param(
    [string]$Stack = $env:SPLUNK_STACK,
    [string]$BaseUrl,
    [string]$User,
    [string]$App = 'dmx',
    [string]$DataPrefix = '/v1/data',
    [string[]]$Resources,
    [switch]$SkipOpenApi,
    [string]$Token = $env:SPLUNK_TOKEN,
    [ValidateSet('Bearer', 'Splunk')]
    [string]$AuthScheme = 'Bearer',
    [ValidateRange(1, 1000)]
    [int]$PageSize = 2,
    [int]$TimeoutSec = 60,
    [string]$OutDir = (Join-Path (Join-Path (Join-Path $PSScriptRoot '..') 'tests') (Join-Path 'fixtures' 'live'))
)

$ErrorActionPreference = 'Stop'

# Windows PowerShell 5.1 may default to TLS 1.0/1.1, which Splunk Cloud refuses.
if ($PSVersionTable.PSVersion.Major -lt 6) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}

# ---------------------------------------------------------------- settings ---
# Keep these lists in step with dmx_inventory/bin/dmx_inventory_lib/client.py and normalize.py.
$ListKeys = @('items', 'results', 'entry', 'data', 'pipelines', 'destinations', 'datasets', 'content', 'values', 'records')
$TotalKeys = @('total', 'totalCount', 'total_count', 'totalResults')
$IdKeys = @('id', '_key', 'uuid', 'pipelineId', 'destinationId', 'datasetId', 'name')
$ModifiedKeys = @('modified', 'updated', 'updatedAt', 'updated_at', 'lastModified', 'last_modified', 'modifiedAt', 'modified_at', 'lastUpdated')
$SecretWords = @('password', 'passwd', 'passphrase', 'pwd', 'secret', 'secrets', 'token', 'tokens', 'credential', 'credentials',
    'apikey', 'privatekey', 'bearer', 'authorization', 'auth', 'sas', 'hmac', 'signature')
$SecretPairs = @('api key', 'access key', 'private key', 'secret key', 'client secret', 'account key', 'signing key', 'shared key', 'connection string')
$Redacted = '***REDACTED***'

# ----------------------------------------------------------------- helpers ---
function Write-Step([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host "   [OK]   $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "   [WARN] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text) { Write-Host "   [FAIL] $Text" -ForegroundColor Red }
function Write-Info([string]$Text) { Write-Host "          $Text" }

function Get-PlainToken {
    if ($Token) { return $Token }
    $secure = Read-Host -Prompt 'Splunk token (input hidden)' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Get-PropNames($Obj) {
    if ($null -eq $Obj -or $Obj -isnot [psobject] -or $Obj -is [string] -or $Obj -is [array]) { return @() }
    return @($Obj.PSObject.Properties | Where-Object { $_.MemberType -eq 'NoteProperty' } | ForEach-Object { $_.Name })
}

function Get-Prop($Obj, [string]$Name) {
    if ($null -eq $Obj) { return $null }
    $p = $Obj.PSObject.Properties[$Name]
    # The leading comma stops PowerShell unwrapping a one-element array into its element.
    if ($p) { return , $p.Value }
    return $null
}

function Invoke-SplunkGet([string]$Path, [hashtable]$Query) {
    $pairs = @()
    foreach ($k in $Query.Keys) { $pairs += ('{0}={1}' -f [uri]::EscapeDataString($k), [uri]::EscapeDataString([string]$Query[$k])) }
    $uri = $script:Root + $Path
    if ($pairs.Count) { $uri += '?' + ($pairs -join '&') }
    $headers = @{ Authorization = "$AuthScheme $script:PlainToken"; Accept = 'application/json' }
    $result = [ordered]@{ Uri = $uri; Status = $null; Body = $null; Error = $null; Ms = 0 }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $r = Invoke-WebRequest -Uri $uri -Headers $headers -Method Get -UseBasicParsing -TimeoutSec $TimeoutSec
        $result.Status = [int]$r.StatusCode
        $result.Body = if ($r.Content -is [byte[]]) { [Text.Encoding]::UTF8.GetString($r.Content) } else { [string]$r.Content }
    }
    catch {
        $resp = $null
        if ($_.Exception.PSObject.Properties['Response']) { $resp = $_.Exception.Response }
        if ($resp) {
            $result.Status = [int]$resp.StatusCode
            if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $result.Body = $_.ErrorDetails.Message }
        }
        else {
            $result.Error = $_.Exception.Message
        }
    }
    $sw.Stop()
    $result.Ms = [int]$sw.ElapsedMilliseconds
    return $result
}

function ConvertFrom-JsonSafe([string]$Text) {
    try { return , (ConvertFrom-Json -InputObject $Text) } catch { return $null }
}

# The OpenAPI document may be YAML (Splunk documents Accept: application/yaml). PowerShell has no YAML
# parser, so this line scan extracts only what the probe uses: version, title and each GET operation.
# Mirrors openapi_doc._scan_yaml(). Returns @{ Version; Title; DocVersion; PathCount; Gets } or $null.
function Get-YamlOpenApi([string]$Text) {
    $keyPattern = '^( *)(?:"([^"]+)"|''([^'']+)''|([^\s:#][^:]*?)) *:(?: +(.*))?$'
    $out = @{ Version = ''; Title = ''; DocVersion = ''; PathCount = 0; Gets = @() }
    $section = $null; $path = $null; $current = $null; $inGet = $false
    $pathIndent = -1; $methodIndent = -1
    foreach ($line in ($Text -split "`r?`n")) {
        if (-not $line.Trim() -or $line.TrimStart().StartsWith('#')) { continue }
        $m = [regex]::Match($line, $keyPattern)
        if (-not $m.Success) { continue }
        $indent = $m.Groups[1].Value.Length
        $key = "$($m.Groups[2].Value)$($m.Groups[3].Value)$($m.Groups[4].Value)"
        $value = $m.Groups[5].Value.Trim()
        if ($value.Length -ge 2 -and $value[0] -eq $value[$value.Length - 1] -and ($value[0] -eq '"' -or $value[0] -eq "'")) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        if ($indent -eq 0) {
            $section = $key; $path = $null; $current = $null; $inGet = $false; $pathIndent = -1; $methodIndent = -1
            if ($key -eq 'openapi' -or $key -eq 'swagger') { $out.Version = $value }
            continue
        }
        if ($section -eq 'info') {
            if ($key -eq 'title' -and -not $out.Title) { $out.Title = $value }
            if ($key -eq 'version' -and -not $out.DocVersion) { $out.DocVersion = $value }
        }
        if ($section -ne 'paths') { continue }
        if ($pathIndent -lt 0) { $pathIndent = $indent }
        if ($indent -eq $pathIndent) {
            $path = $key; $current = $null; $inGet = $false; $methodIndent = -1; $out.PathCount++
        }
        elseif ($null -ne $path -and ($methodIndent -lt 0 -or $indent -eq $methodIndent)) {
            $methodIndent = $indent
            $inGet = ($key -eq 'get')
            if ($inGet) {
                $current = [pscustomobject]@{ SpecPath = $path; Operation = ''; Summary = '' }
                $out.Gets += $current
            }
        }
        elseif ($inGet) {
            if ($key -eq 'operationId' -and -not $current.Operation) { $current.Operation = $value }
            if ($key -eq 'summary' -and -not $current.Summary) { $current.Summary = $value }
        }
    }
    if (-not $out.PathCount) { return $null }
    return $out
}

function Get-ErrorText($Response) {
    if ($Response.Error) { return $Response.Error }
    $j = ConvertFrom-JsonSafe $Response.Body
    if ($j -and @(Get-PropNames $j) -contains 'messages') { return (@($j.messages) | ForEach-Object { $_.text }) -join '; ' }
    if ($Response.Body) { return $Response.Body.Substring(0, [Math]::Min(200, $Response.Body.Length)) }
    return ''
}

# Mirrors client.extract_items(): returns @{ Items; Total; ListKey } or $null if unrecognised.
function Get-Items($Payload, [string]$Type) {
    if ($Payload -is [array]) { return @{ Items = @($Payload); Total = $null; ListKey = '(top-level array)' } }
    $names = @(Get-PropNames $Payload)
    if (-not $names.Count) { return $null }
    $total = $null
    foreach ($k in $TotalKeys) { if ($names -contains $k -and (Get-Prop $Payload $k) -is [ValueType]) { $total = [int](Get-Prop $Payload $k); break } }
    foreach ($pk in @('pagination', 'paging')) {
        if ($null -ne $total -or $names -notcontains $pk) { continue }
        $paging = Get-Prop $Payload $pk
        if (@(Get-PropNames $paging) -contains 'total') { $total = [int]$paging.total }
    }
    $order = @($Type) + @($ListKeys | Where-Object { $_ -ne $Type })
    foreach ($k in $order) {
        if ($names -contains $k) {
            $v = Get-Prop $Payload $k
            if ($v -is [array] -or ($null -ne $v -and $v -is [Collections.IList])) {
                $items = @($v)
                if ($k -eq 'entry') {
                    # Splunk Atom-style entries: flatten {name, content:{...}}
                    $items = @($items | ForEach-Object {
                            $o = [ordered]@{}
                            $content = Get-Prop $_ 'content'
                            foreach ($n in (Get-PropNames $content)) { $o[$n] = Get-Prop $content $n }
                            $entryName = Get-Prop $_ 'name'
                            if (-not $o.Contains('name')) { $o['name'] = $entryName }
                            if (-not $o.Contains('id')) { $o['id'] = $entryName }
                            [pscustomobject]$o
                        })
                }
                return @{ Items = $items; Total = $total; ListKey = $k }
            }
        }
    }
    return $null
}

# Mirrors normalize.is_secret_key().
function Test-SecretKey([string]$Key) {
    $flat = ($Key -replace '[_-]', '').ToLowerInvariant()
    if ($SecretWords -contains $flat) { return $true }
    $words = @([regex]::Matches($Key, '[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+') | ForEach-Object { $_.Value.ToLowerInvariant() })
    foreach ($w in $words) { if ($SecretWords -contains $w) { return $true } }
    for ($i = 0; $i -lt $words.Count - 1; $i++) {
        if ($SecretPairs -contains ($words[$i] + ' ' + $words[$i + 1])) { return $true }
    }
    return $false
}

function Protect-Secrets($Node) {
    if ($null -eq $Node) { return $null }
    if ($Node -is [string] -or $Node -is [ValueType]) { return $Node }
    if ($Node -is [array] -or $Node -is [Collections.IList]) { return , @($Node | ForEach-Object { Protect-Secrets $_ }) }
    $names = @(Get-PropNames $Node)
    if (-not $names.Count) { return $Node }
    $out = [ordered]@{}
    foreach ($n in $names) {
        $v = Get-Prop $Node $n
        $isContainer = ($v -is [array]) -or ($v -is [Collections.IList]) -or (@(Get-PropNames $v).Count -gt 0)
        if ((Test-SecretKey $n) -and -not $isContainer -and $null -ne $v -and "$v" -ne '') { $out[$n] = $Redacted }
        else { $out[$n] = Protect-Secrets $v }
    }
    return [pscustomobject]$out
}

function Get-FirstPresent($Obj, [string[]]$Keys) {
    $names = @(Get-PropNames $Obj)
    foreach ($k in $Keys) {
        if ($names -contains $k) {
            $v = Get-Prop $Obj $k
            if ($null -ne $v -and "$v" -ne '') { return $k }
        }
    }
    return $null
}

function Save-Json([string]$Name, $Value, [switch]$Raw) {
    $path = Join-Path $OutDir $Name
    $text = if ($Raw) { [string]$Value } else { ConvertTo-Json -InputObject $Value -Depth 100 }
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
    return $path
}

# Documented minimums (Data Management Service API, Splunk Cloud Platform).
$CloudMinimums = [ordered]@{
    '10.1' = '10.1.2507.29'; '10.2' = '10.2.2510.24'; '10.3' = '10.3.2512.20'
    '10.4' = '10.4.2604.11'; '10.5' = '10.5.2605.11'
}
$DmxAppMinimum = '10.1.2507'
$DocumentedCapabilities = [ordered]@{
    edit_data_management_pipeline     = 'pipeline definitions'
    edit_data_management_pipeline_job = 'pipeline deployment status'
    edit_datasets                     = 'destinations'
    edit_spl2_datasets                = 'destinations'
}
$RuntimeKeys = @('runtime', 'runtimeType', 'runtime_type', 'processorType')
$Spl2Keys = @('pipelineBody', 'spl2', 'spl', 'SPL2', 'module', 'definition', 'pipeline', 'query')

function ConvertTo-Version([string]$Text) {
    $clean = ($Text -split '[^0-9.]')[0].Trim('.')
    if (-not $clean) { return $null }
    if (-not $clean.Contains('.')) { $clean += '.0' }
    try { return [version]$clean } catch { return $null }
}

# Returns 'ok', 'below:<minimum>' or 'unknown'.
function Test-CloudVersion([string]$Text) {
    $v = ConvertTo-Version $Text
    if ($null -eq $v) { return 'unknown' }
    if ($v -lt [version]'10.1') { return 'below:10.1.2507.29' }
    $branch = '{0}.{1}' -f $v.Major, $v.Minor
    if ($CloudMinimums.Contains($branch)) {
        $min = [version]$CloudMinimums[$branch]
        if ($v -ge $min) { return 'ok' } else { return "below:$min" }
    }
    return 'ok'  # 10.6 and later
}

function Get-RuntimeCounts($Items) {
    $counts = [ordered]@{}
    foreach ($i in $Items) {
        $k = Get-FirstPresent $i $RuntimeKeys
        $value = if ($k) { [string](Get-Prop $i $k) } else { '(none)' }
        if ($counts.Contains($value)) { $counts[$value]++ } else { $counts[$value] = 1 }
    }
    return $counts
}

function Get-Spl2Info($Obj) {
    $k = Get-FirstPresent $Obj $Spl2Keys
    if (-not $k) { return $null }
    $v = Get-Prop $Obj $k
    return [ordered]@{ field = $k; is_text = ($v -is [string]); chars = ("$v").Length; multiline = ("$v").Contains("`n") }
}

function Save-Scrubbed([string]$Name, $Json) {
    $scrubbed = Protect-Secrets $Json
    $cleanText = ConvertTo-Json -InputObject $scrubbed -Depth 100 -Compress
    Save-Json "$Name.scrubbed.json" $scrubbed | Out-Null
    return ([regex]::Matches($cleanText, [regex]::Escape($Redacted))).Count
}

# The contract lists operations under e.g. /servicesNS/{user}/{app}/dms/v1alpha1/data/...; only the part
# after /data is appended to the real base ($DmxBase$DataPrefix).
function Get-DataRelativePath([string]$Path) {
    $rel = [regex]::Replace($Path, '^(?:/[^/]+)*?/data(?=/|$)', '')
    if (-not $rel) { return '/' }
    return $rel
}

function Get-NameFromPath([string]$Path) {
    $literal = @($Path.Trim('/').Split('/') | Where-Object { $_ -and $_ -notmatch '^\{.*\}$' })
    if ($literal.Count) { return $literal[-1] } else { return 'root' }
}

# Calls one list operation. Returns @{ Result = <ordered dict>; Items = <array> }.
function Invoke-ListCheck([string]$Name, [string]$Path) {
    Write-Step "5. List: $Path"
    $res = [ordered]@{ path = $Path; http_status = $null; ok = $false }
    $out = @{ Result = $res; Items = @() }

    $r = Invoke-SplunkGet $Path @{ output_mode = 'json'; offset = 0; count = $PageSize }
    $res.http_status = $r.Status
    $res.elapsed_ms = $r.Ms
    if ($r.Status -ne 200) {
        $res.error = if ($null -eq $r.Status) { $r.Error } else { Get-ErrorText $r }
        Write-Fail "HTTP $($r.Status): $($res.error)"
        switch ($r.Status) {
            401 { Write-Info 'Token rejected for this resource. Check the token and that -User matches the token user.' }
            403 { Write-Info "Forbidden: the token's role lacks the capability for this resource (see step 2)." }
            404 { Write-Info 'Not found: check the search head, the Data Management app version, the namespace (-User, -App) and the resource prefix (-DataPrefix).' }
        }
        return $out
    }
    $rawPath = Save-Json "$Name.json" $r.Body -Raw
    $json = ConvertFrom-JsonSafe $r.Body
    if ($null -eq $json -and $r.Body.Trim() -ne 'null') {
        $res.error = 'response is not JSON'
        Write-Fail "Response is not JSON (saved to $rawPath). First 200 chars:"
        Write-Info $r.Body.Substring(0, [Math]::Min(200, $r.Body.Length))
        return $out
    }
    $topKeys = if ($json -is [array]) { @('(array)') } else { @(Get-PropNames $json) }
    $res.top_level_keys = $topKeys
    $parsed = Get-Items $json $Name
    if ($null -eq $parsed) {
        $res.error = 'unrecognised response shape'
        Write-Fail "HTTP 200, but the app wouldn't recognise this shape. Top-level keys: $($topKeys -join ', ')"
        Write-Info "Saved to $rawPath. Send a scrubbed copy so client.py can be extended."
        return $out
    }
    $items = @($parsed.Items)
    $out.Items = $items
    $res.ok = $true
    $res.list_key = $parsed.ListKey
    $res.total = $parsed.Total
    $res.first_page_count = $items.Count
    Write-Ok ("HTTP 200 in $($r.Ms) ms; objects under '$($parsed.ListKey)'; first page: $($items.Count)" +
        $(if ($null -ne $parsed.Total) { "; total: $($parsed.Total)" } else { '; no total field' }))

    if ($items.Count) {
        $first = $items[0]
        $res.object_keys = @(Get-PropNames $first)
        $res.id_field = Get-FirstPresent $first $IdKeys
        $res.modified_field = Get-FirstPresent $first $ModifiedKeys
        $res.runtime_counts = Get-RuntimeCounts $items
        $res.spl2_in_list = Get-Spl2Info $first
        Write-Info "Object fields: $($res.object_keys -join ', ')"
        if ($res.id_field) { Write-Ok "ID field: '$($res.id_field)'" } else { Write-Warn 'No recognised ID field; the app will fall back to a content hash.' }
        if ($res.modified_field) { Write-Ok "Modified-time field: '$($res.modified_field)'" } else { Write-Info 'No modified-time field; change detection uses content hashes.' }
        Write-Info ('Runtime values on this page: ' + (($res.runtime_counts.Keys | ForEach-Object { "$_=$($res.runtime_counts[$_])" }) -join ', '))
        if ($res.spl2_in_list) { Write-Info "SPL2-like field in list results: '$($res.spl2_in_list.field)' ($($res.spl2_in_list.chars) chars)" }
        elseif ($Name -match 'pipeline') { Write-Info 'No SPL2 field in list results; the detail operation must supply it.' }
        $sizes = @($items | ForEach-Object { (ConvertTo-Json -InputObject $_ -Depth 100 -Compress).Length })
        $res.max_object_chars = ($sizes | Measure-Object -Maximum).Maximum
        Write-Info "Largest object on this page: $($res.max_object_chars) characters"
        $res.redactions = Save-Scrubbed $Name $json
        if ($res.redactions) { Write-Info "Redacted $($res.redactions) credential-like value(s) in $Name.scrubbed.json" }
    }
    else {
        Write-Info 'First page is empty; nothing to inspect. Create a test object and re-run if you need samples.'
        Save-Json "$Name.scrubbed.json" $json | Out-Null
    }

    # Pagination
    if ($items.Count -ge $PageSize) {
        $r2 = Invoke-SplunkGet $Path @{ output_mode = 'json'; offset = $PageSize; count = $PageSize }
        $p2 = if ($r2.Status -eq 200) { Get-Items (ConvertFrom-JsonSafe $r2.Body) $Name } else { $null }
        if ($null -eq $p2) {
            $res.pagination = "second page failed (HTTP $($r2.Status))"
            Write-Warn "Second page request failed: HTTP $($r2.Status)"
        }
        elseif (@($p2.Items).Count -eq 0) {
            $res.pagination = 'offset honoured (second page empty)'
            Write-Ok 'offset/count honoured (second page empty)'
        }
        elseif ((ConvertTo-Json -InputObject @($p2.Items)[0] -Depth 100 -Compress) -eq (ConvertTo-Json -InputObject $items[0] -Depth 100 -Compress)) {
            $res.pagination = 'offset ignored'
            Write-Warn 'offset seems to be ignored (same first object). Check the OpenAPI parameters for the real paging names.'
        }
        else {
            $res.pagination = 'offset honoured'
            Write-Ok 'offset/count honoured (second page differs)'
        }
        if ($items.Count -gt $PageSize) {
            $res.pagination += '; count ignored (page larger than requested)'
            Write-Warn "count seems to be ignored: asked for $PageSize, got $($items.Count)."
        }
    }
    else {
        $res.pagination = 'not tested (fewer objects than page size)'
        Write-Info "Pagination not tested: fewer than $PageSize objects."
    }
    return $out
}

# Calls a per-object GET operation (detail or status) for one object ID.
function Invoke-ObjectCheck([string]$Name, [string]$Template, [string]$FullTemplate, [string]$ObjectId) {
    $path = [regex]::Replace($FullTemplate, '\{[^}]+\}', [uri]::EscapeDataString($ObjectId))
    Write-Step "5. Object: $Template  (id $ObjectId)"
    $res = [ordered]@{ template = $Template; path = $path; http_status = $null; ok = $false }
    $r = Invoke-SplunkGet $path @{ output_mode = 'json' }
    $res.http_status = $r.Status
    if ($r.Status -ne 200) {
        $res.error = if ($null -eq $r.Status) { $r.Error } else { Get-ErrorText $r }
        Write-Warn "HTTP $($r.Status): $($res.error)"
        if ($r.Status -eq 403) { Write-Info 'Status and lifecycle operations need edit_data_management_pipeline_job (step 2).' }
        return $res
    }
    Save-Json "$Name.json" $r.Body -Raw | Out-Null
    $json = ConvertFrom-JsonSafe $r.Body
    $res.ok = $true
    $res.fields = if ($json -is [array]) { @('(array)') } else { @(Get-PropNames $json) }
    $res.spl2 = Get-Spl2Info $json
    $res.runtime_field = Get-FirstPresent $json $RuntimeKeys
    $res.redactions = Save-Scrubbed $Name $json
    Write-Ok "HTTP 200; fields: $($res.fields -join ', ')"
    if ($res.spl2) {
        Write-Ok ("SPL2 in '$($res.spl2.field)': $($res.spl2.chars) chars" + $(if ($res.spl2.multiline) { ', multiline' } else { '' }))
    }
    return $res
}

# -------------------------------------------------------------------- main ---
if (-not $BaseUrl) {
    if (-not $Stack) { throw 'Set -Stack (or $env:SPLUNK_STACK), or -BaseUrl.' }
    $hostName = if ($Stack.Contains('.')) { $Stack } else { "$Stack.splunkcloud.com" }
    $BaseUrl = "https://${hostName}:8089"
}
$script:Root = $BaseUrl.TrimEnd('/')
$DataPrefix = '/' + $DataPrefix.Trim('/')
$script:PlainToken = Get-PlainToken
if (-not $script:PlainToken) { throw 'No token given.' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$summary = [ordered]@{
    probed_at  = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    target     = $script:Root
    ps_version = $PSVersionTable.PSVersion.ToString()
    server     = $null
    identity   = $null
    dmx_app    = $null
    openapi    = $null
    resource_base = $null
    endpoints  = [ordered]@{}
    objects    = [ordered]@{}
}
$allGood = $true

Write-Host "DMX Inventory - Phase 0 probe  ->  $($script:Root)"

# 1. Connectivity, token and Splunk Cloud version ----------------------------
Write-Step '1. Connectivity, token and Splunk version (/services/server/info)'
$r = Invoke-SplunkGet '/services/server/info' @{ output_mode = 'json' }
if ($r.Status -eq 200) {
    $c = (ConvertFrom-JsonSafe $r.Body).entry[0].content
    $version = [string](Get-Prop $c 'version')
    $check = Test-CloudVersion $version
    $summary.server = [ordered]@{ version = $version; server_name = Get-Prop $c 'serverName'; instance_type = Get-Prop $c 'instance_type'; dmx_api_minimum = $check }
    Write-Ok "Reached $(Get-Prop $c 'serverName'), Splunk $version, instance_type=$(Get-Prop $c 'instance_type') ($($r.Ms) ms)"
    if ($check -eq 'ok') { Write-Ok 'Version meets the documented minimum for the Data Management Service API.' }
    elseif ($check -like 'below:*') { Write-Warn "Below the documented minimum for this branch ($($check.Substring(6))). The API may be missing." }
    else { Write-Warn "Couldn't parse version '$version'." }
    $v = ConvertTo-Version $version
    if ($v -and $v -lt [version]'10.2') { Write-Warn 'The DMX Inventory app itself needs Splunk 10.2+ (python.required = 3.13/3.14).' }
}
elseif ($null -eq $r.Status) {
    Write-Fail "No HTTP response: $($r.Error)"
    Write-Info 'Check the host name, network access to port 8089 (ACS search-api allow list), certificate trust and any proxy.'
    $summary.server = [ordered]@{ error = $r.Error }
    Save-Json 'summary.json' $summary | Out-Null
    exit 1
}
else {
    Write-Fail "HTTP $($r.Status): $(Get-ErrorText $r)"
    if ($r.Status -eq 401) { Write-Info 'Token rejected. Check it is valid, not expired, and that -AuthScheme matches (Bearer for tokens).' }
    $summary.server = [ordered]@{ http_status = $r.Status; error = Get-ErrorText $r }
    Save-Json 'summary.json' $summary | Out-Null
    exit 1
}

# 2. Identity, roles and documented capabilities -----------------------------
Write-Step '2. Token user, roles and documented capabilities'
$r = Invoke-SplunkGet '/services/authentication/current-context' @{ output_mode = 'json' }
if ($r.Status -eq 200) {
    $c = (ConvertFrom-JsonSafe $r.Body).entry[0].content
    # Assign first: @(Get-Prop ...) would nest the array Get-Prop returns intact.
    $roles = Get-Prop $c 'roles'; $roles = @($roles)
    $caps = Get-Prop $c 'capabilities'; $caps = @($caps)
    $username = [string](Get-Prop $c 'username')
    $documented = [ordered]@{}
    foreach ($cap in $DocumentedCapabilities.Keys) { $documented[$cap] = ($caps -contains $cap) }
    $relevant = @($caps | Where-Object { $_ -match 'dmx|ingest|pipeline|data_?manag|processor|edge|destination|dataset' } | Sort-Object)
    $summary.identity = [ordered]@{ username = $username; roles = $roles; capability_count = $caps.Count
        documented_capabilities = $documented; dmx_related_capabilities = $relevant }
    Write-Ok "User '$username', roles: $($roles -join ', ')"
    foreach ($cap in $DocumentedCapabilities.Keys) {
        if ($documented[$cap]) { Write-Ok "$cap ($($DocumentedCapabilities[$cap]))" }
        else { Write-Warn "Missing $cap ($($DocumentedCapabilities[$cap]))" }
    }
    Write-Info 'These are edit capabilities. The probe and the app only make GET requests.'
    if (-not $User) { $User = $username }
}
else {
    Write-Warn "current-context returned HTTP $($r.Status): $(Get-ErrorText $r)"
}
if (-not $User) {
    Write-Fail 'No user context: pass -User (the user the token authenticates as).'
    Save-Json 'summary.json' $summary | Out-Null
    exit 1
}
$DmxBase = "/servicesNS/$([uri]::EscapeDataString($User))/$App"

# 3. Data Management app ------------------------------------------------------
Write-Step "3. Data Management app (/services/apps/local/$App)"
$r = Invoke-SplunkGet "/services/apps/local/$App" @{ output_mode = 'json' }
if ($r.Status -eq 200) {
    $c = (ConvertFrom-JsonSafe $r.Body).entry[0].content
    $appVersion = [string](Get-Prop $c 'version')
    $summary.dmx_app = [ordered]@{ version = $appVersion; label = Get-Prop $c 'label'; disabled = Get-Prop $c 'disabled' }
    $av = ConvertTo-Version $appVersion
    if ($av -and $av -ge [version]$DmxAppMinimum) { Write-Ok "Version $appVersion (minimum $DmxAppMinimum)" }
    elseif ($av) { Write-Warn "Version $appVersion is below the documented minimum $DmxAppMinimum." }
    else { Write-Warn "Couldn't parse app version '$appVersion'." }
    if ("$(Get-Prop $c 'disabled')" -in @('True', 'true', '1')) { Write-Warn 'The app is disabled.' }
}
else {
    $summary.dmx_app = [ordered]@{ http_status = $r.Status; error = Get-ErrorText $r }
    Write-Warn "HTTP $($r.Status): $(Get-ErrorText $r)"
    Write-Info 'Check this is the search head serving the Data Management APIs app.'
}

# 4. OpenAPI document ---------------------------------------------------------
$getOps = @()
$prefix = $DataPrefix
if (-not $SkipOpenApi) {
    Write-Step "4. OpenAPI document ($DmxBase/openapi/v1)"
    $r = Invoke-SplunkGet "$DmxBase/openapi/v1" @{}
    $spec = if ($r.Status -eq 200) { ConvertFrom-JsonSafe $r.Body } else { $null }
    $doc = $null
    if ($null -ne $spec -and (Get-Prop $spec 'paths')) {
        $info = Get-Prop $spec 'info'
        $doc = @{ Format = 'json'; Title = [string](Get-Prop $info 'title'); DocVersion = [string](Get-Prop $info 'version'); Gets = @() }
        foreach ($p in (Get-Prop $spec 'paths').PSObject.Properties) {
            $get = Get-Prop $p.Value 'get'
            if ($null -eq $get) { continue }
            $doc.Gets += [pscustomobject]@{ SpecPath = $p.Name; Operation = [string](Get-Prop $get 'operationId'); Summary = [string](Get-Prop $get 'summary') }
        }
    }
    elseif ($r.Status -eq 200 -and $null -eq $spec) {
        $doc = Get-YamlOpenApi $r.Body
        if ($null -ne $doc) { $doc.Format = 'yaml' }
    }
    if ($null -ne $doc) {
        $specPath = Save-Json "openapi.$($doc.Format)" $r.Body -Raw
        $servers = @()
        if ($doc.Format -eq 'json') {
            # Assign before enumerating: Get-Prop returns arrays intact, so piping it directly would pass one item.
            $serverList = Get-Prop $spec 'servers'
            $servers = @(@($serverList) | Where-Object { $_ } | ForEach-Object { [string](Get-Prop $_ 'url') })
        }
        foreach ($g in $doc.Gets) {
            $rel = Get-DataRelativePath $g.SpecPath
            $getOps += [pscustomobject]@{
                Path = $rel; SpecPath = $g.SpecPath; Operation = $g.Operation; Summary = $g.Summary
                Placeholders = ([regex]::Matches($rel, '\{[^}]+\}')).Count
            }
        }
        $summary.openapi = [ordered]@{
            format = $doc.Format; title = $doc.Title; version = $doc.DocVersion; servers = $servers
            get_operations = @($getOps | ForEach-Object { [ordered]@{ path = $_.SpecPath; resource = $_.Path; operation = $_.Operation; summary = $_.Summary } })
        }
        Write-Ok "Saved $specPath ($(@($getOps).Count) GET operations; title '$($summary.openapi.title)', version $($summary.openapi.version))"
        if ($servers.Count) { Write-Info "servers: $($servers -join ', ')" }
        $relevantOps = @($getOps | Where-Object { "$($_.Path) $($_.Summary)" -match 'pipeline|destination|dataset|job|status' })
        if ($relevantOps.Count) { $relevantOps | Format-Table SpecPath, Path, Operation, Summary -AutoSize -Wrap | Out-String | Write-Host }
        else { Write-Warn 'No GET operation mentions pipelines, destinations, datasets, jobs or status. Inspect the saved OpenAPI document.' }
    }
    else {
        $summary.openapi = [ordered]@{ http_status = $r.Status; error = $(if ($null -eq $spec -and $r.Status -eq 200) { 'not an OpenAPI document' } else { Get-ErrorText $r }) }
        Write-Warn "No OpenAPI document (HTTP $($r.Status)): $($summary.openapi.error)"
        Write-Info 'Falling back to -Resources (default: pipelines, destinations).'
    }
}
$resourceBase = "$DmxBase$prefix"
$summary.resource_base = $resourceBase
Write-Info "Resource base: $resourceBase"

# 5. List, detail and status operations --------------------------------------
if ($Resources) {
    # -File passes "a,b" as one string, so split on commas as well.
    $listTemplates = @($Resources | ForEach-Object { $_ -split ',' } | Where-Object { $_.Trim() } | ForEach-Object { '/' + $_.Trim().Trim('/') })
}
elseif (@($getOps).Count) {
    $listTemplates = @($getOps | Where-Object { $_.Placeholders -eq 0 -and $_.Path -match 'pipeline|destination' } | ForEach-Object { $_.Path })
}
else {
    $listTemplates = @('/pipelines', '/destinations')
}
if (-not $listTemplates.Count) {
    $allGood = $false
    Write-Fail 'No list operations to call. Pass -Resources, e.g. -Resources pipelines,destinations.'
}

foreach ($template in $listTemplates) {
    $name = Get-NameFromPath $template
    $check = Invoke-ListCheck $name "$resourceBase$template"
    $summary.endpoints[$name] = $check.Result
    if (-not $check.Result.ok) { $allGood = $false; continue }
    $items = @($check.Items)
    if (-not $items.Count) { continue }
    $idKey = $check.Result.id_field
    if (-not $idKey) { continue }
    $objectId = [string](Get-Prop $items[0] $idKey)

    # Per-object GET operations under this list path, e.g. /pipelines/{id} and /pipelines/{id}/status
    $objectOps = @($getOps | Where-Object { $_.Placeholders -eq 1 -and $_.Path.StartsWith($template.TrimEnd('/') + '/{') })
    if (-not @($getOps).Count) {
        $objectOps = @([pscustomobject]@{ Path = $template.TrimEnd('/') + '/{id}' })
    }
    foreach ($op in $objectOps) {
        $rest = $op.Path.Substring($template.TrimEnd('/').Length)
        $suffix = @($rest.Split('/') | Where-Object { $_ -and $_ -notmatch '^\{.*\}$' })
        $kind = if ($suffix.Count) { $suffix -join '_' } else { 'detail' }
        $summary.objects["$name.$kind"] = Invoke-ObjectCheck "$name.$kind" $op.Path "$resourceBase$($op.Path)" $objectId
    }
}

# Summary ---------------------------------------------------------------------
$summaryPath = Save-Json 'summary.json' $summary
Write-Step 'Summary'
$rows = foreach ($ep in $summary.endpoints.Keys) {
    $e = $summary.endpoints[$ep]
    $get = { param($k) if ($e.Contains($k)) { $e[$k] } else { $null } }
    [pscustomobject]@{
        Resource   = $ep
        HTTP       = $e.http_status
        Recognised = $e.ok
        Objects    = & $get 'first_page_count'
        Total      = & $get 'total'
        IdField    = & $get 'id_field'
        Pagination = & $get 'pagination'
    }
}
$rows | Format-Table -AutoSize | Out-String | Write-Host
if ($summary.objects.Count) {
    $summary.objects.Keys | ForEach-Object {
        $o = $summary.objects[$_]
        [pscustomobject]@{ Operation = $_; HTTP = $o.http_status; OK = $o.ok; SPL2 = $(if ($o.Contains('spl2') -and $o.spl2) { $o.spl2.field } else { '' }) }
    } | Format-Table -AutoSize | Out-String | Write-Host
}
Write-Host "Results: $summaryPath"
Write-Host "Samples: $OutDir"
Write-Host '  <name>.json           raw responses - may contain secrets, do not share or commit' -ForegroundColor Yellow
Write-Host '  <name>.scrubbed.json  credential-like values redacted - review before sharing'
Write-Host '  openapi.json / .yaml  the API contract to map the collector to'
Write-Host ''
Write-Host 'Next: compare one known pipeline (full SPL2, source partition, destinations, status)'
Write-Host 'with the Pipelines UI, then run "| dmxcollect dry_run=t" on the search head.'

$script:PlainToken = $null
if ($allGood) { exit 0 } else { exit 1 }
