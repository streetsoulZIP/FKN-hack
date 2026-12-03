param([string]$ResumeId)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$keyPath = Join-Path $repo '.secrets/nanogpt-api-key.dpapi'
$secureKey = Get-Content -LiteralPath $keyPath -Raw | ConvertTo-SecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)

try {
    $env:LLM_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    $env:LLM_API_URL = 'https://api.nano-gpt.com/api/v1/chat/completions'
    $runArgs = if ($ResumeId) { @('--resume', $ResumeId, '--model-api') }
               else { @('--all', '--model-api') }
    & python -X utf8 (Join-Path $PSScriptRoot 'run.py') @runArgs
    exit $LASTEXITCODE
} finally {
    Remove-Item Env:LLM_API_KEY -ErrorAction SilentlyContinue
    Remove-Item Env:LLM_API_URL -ErrorAction SilentlyContinue
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
