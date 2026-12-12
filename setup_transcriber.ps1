$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$ToolsDir = Join-Path $ProjectRoot 'tools'
$ModelsDir = Join-Path $ProjectRoot 'models'
$TempDir = Join-Path $ToolsDir 'extract_temp'
$ZipPath = Join-Path $ToolsDir 'whisper-bin-x64.zip'
$ModelPath = Join-Path $ModelsDir 'ggml-tiny.en-q5_1.bin'

New-Item -ItemType Directory -Force -Path $ToolsDir, $ModelsDir | Out-Null

Write-Host 'Downloading whisper.cpp Windows x64 CPU tools...'
$BinaryUrl = 'https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip'
Invoke-WebRequest -Uri $BinaryUrl -OutFile $ZipPath
$ExpectedBinarySha256 = 'ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b'
$ActualBinarySha256 = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ActualBinarySha256 -ne $ExpectedBinarySha256) {
    throw "whisper.cpp archive checksum mismatch. Expected $ExpectedBinarySha256 but received $ActualBinarySha256."
}

if (Test-Path $TempDir) {
    Remove-Item -LiteralPath $TempDir -Recurse -Force
}
Expand-Archive -LiteralPath $ZipPath -DestinationPath $TempDir -Force
$WhisperCli = Get-ChildItem -LiteralPath $TempDir -Filter 'whisper-cli.exe' -Recurse -File | Select-Object -First 1
if (-not $WhisperCli) {
    throw 'whisper-cli.exe was not found inside the downloaded archive.'
}

# Keep the executable beside its DLL files so Windows can load the runtime dependencies.
$BinaryFolder = $WhisperCli.Directory.FullName
Get-ChildItem -LiteralPath $BinaryFolder -File | Copy-Item -Destination $ToolsDir -Force
Remove-Item -LiteralPath $TempDir -Recurse -Force
Remove-Item -LiteralPath $ZipPath -Force

Write-Host 'Downloading the small English Whisper model (about 31 MB)...'
$ModelUrl = 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en-q5_1.bin'
Invoke-WebRequest -Uri $ModelUrl -OutFile $ModelPath
$ExpectedModelSha1 = '3fb92ec865cbbc769f08137f22470d6b66e071b6'
$ActualModelSha1 = (Get-FileHash -LiteralPath $ModelPath -Algorithm SHA1).Hash.ToLowerInvariant()
if ($ActualModelSha1 -ne $ExpectedModelSha1) {
    throw "Whisper model checksum mismatch. Expected $ExpectedModelSha1 but received $ActualModelSha1."
}

if (-not (Test-Path (Join-Path $ToolsDir 'whisper-cli.exe'))) {
    throw 'Installation failed: whisper-cli.exe is missing from the tools folder.'
}

Write-Host ''
Write-Host 'SUCCESS: local Whisper transcription is installed.' -ForegroundColor Green
Write-Host 'No paid API key or subscription was used.'
