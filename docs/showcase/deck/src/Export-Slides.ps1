param(
    [Parameter(Mandatory)][string]$Deck,
    [Parameter(Mandatory)][string]$OutDir,
    [int[]]$Slides = @(),
    [int]$Width = 1920,
    [int]$Height = 1080
)
# Renders a deck's slides to PNG through PowerPoint, for review. It opens a temporary copy, so the deck's own timestamp
# never changes. If PowerPoint is already running, only this presentation is closed.
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $OutDir | Out-Null
$copy = Join-Path ([IO.Path]::GetTempPath()) ("deck-review-{0}.pptx" -f [guid]::NewGuid().ToString('N'))
Copy-Item -LiteralPath (Resolve-Path $Deck).Path -Destination $copy
$wasRunning = [bool](Get-Process POWERPNT -ErrorAction SilentlyContinue)
$ppt = New-Object -ComObject PowerPoint.Application
try {
    $pres = $ppt.Presentations.Open($copy, $true, $false, $false)
    try {
        $count = $pres.Slides.Count
        $list = if ($Slides.Count) { $Slides } else { 1..$count }
        foreach ($i in $list) {
            $pres.Slides.Item($i).Export((Join-Path $OutDir ("slide-{0:D2}.png" -f $i)), 'PNG', $Width, $Height)
        }
        "Exported $($list.Count) of $count slides to $OutDir"
    } finally { $pres.Close() }
} finally {
    if (-not $wasRunning) { $ppt.Quit() }
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($ppt)
    Remove-Item -LiteralPath $copy -Force -ErrorAction SilentlyContinue
}
