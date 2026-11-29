$ErrorActionPreference = 'Stop'
$reportDirectory = Split-Path -Parent $PSScriptRoot
$sourcePath = Join-Path $reportDirectory 'LR2_report.docx'
$targetPath = Join-Path $reportDirectory 'LR2_report.pdf'
$reportWord = $null
$reportDocument = $null

try {
    $reportWord = New-Object -ComObject Word.Application
    $reportWord.Visible = $false
    $reportWord.DisplayAlerts = 0
    $reportWord.AutomationSecurity = 3
    $reportDocument = $reportWord.Documents.Open($sourcePath, $false, $true)
    $reportDocument.ExportAsFixedFormat($targetPath, 17)
    Write-Output $targetPath
}
finally {
    if ($null -ne $reportDocument) { $reportDocument.Close(0) }
    if ($null -ne $reportWord) { $reportWord.Quit(0) }
}
