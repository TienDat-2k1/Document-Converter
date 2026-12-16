param([string]$Python = "python", [string]$TesseractDirectory, [switch]$SkipDependencies, [switch]$SkipModels)
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    if (-not $SkipDependencies) {
        & $Python -c "import sys; assert sys.version_info[:2] == (3, 13) and sys.maxsize > 2**32"
        if ($LASTEXITCODE) { throw "Use Python 3.13 x64." }
        & $Python -m venv .venv
        if ($LASTEXITCODE) { throw "Could not create the virtual environment." }
        & .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
        if ($LASTEXITCODE) { throw "Dependency installation failed." }
    }
    New-Item -ItemType Directory -Force models/tessdata, models/engine | Out-Null
    if (-not $SkipModels) {
        $hashes = @{
            'eng.traineddata' = '7D4322BD2A7749724879683FC3912CB542F19906C83BCC1A52132556427170B2'
            'osd.traineddata' = '9CF5D576FCC47564F11265841E5CA839001E7E6F38FF7F7AACF46D15A96B00FF'
            'vie.traineddata' = '79DF64CAF7BCFB2A27DF5042ECB6121E196EADA34DA774956995747636D5BFA1'
            'LICENSE' = 'CFC7749B96F63BD31C3C42B5C471BF756814053E847C10F3EB003417BC523D30'
        }
        foreach ($name in $hashes.Keys) {
            $target = Join-Path "models/tessdata" $name
            if ((Test-Path -LiteralPath $target) -and (Get-FileHash -LiteralPath $target).Hash -eq $hashes[$name]) { continue }
            $partial = "$target.part"
            try {
                & curl.exe -fLsS "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$name" -o $partial
                if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $partial).Hash -ne $hashes[$name]) { throw "Model verification failed for $name." }
                Move-Item -LiteralPath $partial -Destination $target -Force
            } finally {
                if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
            }
        }
    }
    if ($TesseractDirectory) {
        $engine = Join-Path $TesseractDirectory "tesseract.exe"
        if (-not (Test-Path -LiteralPath $engine -PathType Leaf)) { throw "Tesseract directory is missing tesseract.exe." }
        Copy-Item -LiteralPath $engine -Destination models/engine
        Get-ChildItem -LiteralPath $TesseractDirectory -File -Filter "*.dll" | Copy-Item -Destination models/engine
        $pdfFont = Join-Path $TesseractDirectory "tessdata/pdf.ttf"
        if (-not (Test-Path -LiteralPath $pdfFont -PathType Leaf)) { throw "Tesseract directory is missing tessdata/pdf.ttf." }
        Copy-Item -LiteralPath $pdfFont -Destination models/tessdata
        foreach ($notice in "LICENSE", "AUTHORS", "README.md") {
            $noticePath = Join-Path $TesseractDirectory "doc/$notice"
            if (Test-Path -LiteralPath $noticePath) { Copy-Item -LiteralPath $noticePath -Destination models/engine }
        }
    }
} finally {
    Pop-Location
}
