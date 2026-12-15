# Single-connection, resumable "ollama pull" for networks that kill parallel downloads.
param([string]$Name = "qwen3-vl", [string]$Tag = "4b-instruct")
$ErrorActionPreference = "Stop"
$root  = "$env:USERPROFILE\.ollama\models"
$blobs = "$root\blobs"
$reg   = "https://registry.ollama.ai/v2/library/$Name"
New-Item -ItemType Directory -Force $blobs | Out-Null

# Clear Ollama's own stalled parallel-download leftovers
Get-ChildItem $blobs -Filter "*-partial*" -File -ErrorAction SilentlyContinue | Remove-Item -Force

$manifest = curl.exe -s -H "Accept: application/vnd.docker.distribution.manifest.v2+json" "$reg/manifests/$Tag"
$j = $manifest | ConvertFrom-Json
$items = @($j.config) + @($j.layers)

foreach ($l in $items) {
    $hex = $l.digest.Substring(7)
    $dest = "$blobs\sha256-$hex"
    if (Test-Path $dest) { Write-Output "have  $($l.digest.Substring(0,19)) ($([math]::Round($l.size/1MB)) MB)"; continue }
    $tmp = "$dest.dl"
    Write-Output "get   $($l.digest.Substring(0,19)) ($([math]::Round($l.size/1MB)) MB)"
    for ($try = 1; $try -le 50; $try++) {
        curl.exe -s -S -L -C - --retry 10 --retry-delay 5 --speed-limit 1000 --speed-time 60 -o $tmp "$reg/blobs/$($l.digest)"
        if ((Test-Path $tmp) -and (Get-Item $tmp).Length -ge $l.size) { break }
        Write-Output "  retry $try at $([math]::Round((Get-Item $tmp -ErrorAction SilentlyContinue).Length/1MB)) MB"
        Start-Sleep 5
    }
    $h = (Get-FileHash $tmp -Algorithm SHA256).Hash.ToLower()
    if ($h -ne $hex) { Remove-Item $tmp; throw "hash mismatch for $($l.digest)" }
    Move-Item $tmp $dest
    Write-Output "  ok, sha256 verified"
}

$mdir = "$root\manifests\registry.ollama.ai\library\$Name"
New-Item -ItemType Directory -Force $mdir | Out-Null
[IO.File]::WriteAllText("$mdir\$Tag", $manifest)
Write-Output "MANIFEST WRITTEN - model ready: ${Name}:${Tag}"
