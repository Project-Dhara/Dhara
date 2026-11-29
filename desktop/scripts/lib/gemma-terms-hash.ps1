<#
.SYNOPSIS
  Shared Gemma terms hash rule (body-only SHA-256).

.DESCRIPTION
  Each source file has a fixed 3-line header (SOURCE:, RETRIEVED:, blank).
  Hash covers body only: UTF-8 without BOM, LF endings, one trailing newline.
  Hash = SHA-256(Terms body || Prohibited body).
#>

function Get-GemmaLicenseBody {
  param([Parameter(Mandatory)][string]$Path)
  # Read as bytes then UTF-8 so we control BOM stripping (avoid char-index surprises).
  $bytes = [System.IO.File]::ReadAllBytes($Path)
  $offset = 0
  if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
    $offset = 3
  }
  $raw = [System.Text.Encoding]::UTF8.GetString($bytes, $offset, $bytes.Length - $offset)
  $raw = $raw -replace "`r`n", "`n" -replace "`r", "`n"
  $sep = $raw.IndexOf("`n`n")
  if ($sep -lt 0) {
    throw "Gemma license file missing blank line after header: $Path"
  }
  $header = $raw.Substring(0, $sep)
  $headerLines = @($header -split "`n")
  $sourceLine = [string]$headerLines[0]
  $retrievedLine = if ($headerLines.Count -ge 2) { [string]$headerLines[1] } else { '' }
  if ($headerLines.Count -lt 2) {
    throw "Gemma license file missing 3-line header: $Path"
  }
  if (-not $sourceLine.StartsWith('SOURCE:')) {
    throw "Gemma license file missing SOURCE header: $Path (got: $sourceLine)"
  }
  if (-not $retrievedLine.StartsWith('RETRIEVED:')) {
    throw "Gemma license file missing RETRIEVED header: $Path"
  }
  $body = $raw.Substring($sep + 2)
  $body = $body.TrimEnd("`n", "`r") + "`n"
  return $body
}

function Get-GemmaTermsHash {
  param(
    [Parameter(Mandatory)][string]$TermsPath,
    [Parameter(Mandatory)][string]$ProhibitedPath
  )
  $termsBody = Get-GemmaLicenseBody -Path $TermsPath
  $prohibitedBody = Get-GemmaLicenseBody -Path $ProhibitedPath
  $combined = $termsBody + $prohibitedBody
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($combined)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $hash = $sha.ComputeHash($bytes)
  } finally {
    $sha.Dispose()
  }
  return ([System.BitConverter]::ToString($hash) -replace '-', '').ToLowerInvariant()
}

function Get-GemmaNoticeString {
  return 'Gemma is provided under and subject to the Gemma Terms of Use found at gemma.ai/resources/terms'
}
