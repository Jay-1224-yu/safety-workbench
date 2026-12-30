param([Parameter(Mandatory=$true)][string]$Path, [switch]$Pdf)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$storage = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$pdfDocument = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$renderer = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]
$memoryStream = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$fileStream = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType=WindowsRuntime]
$decoder = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$softwareBitmap = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$pixelFormat = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$alphaMode = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$language = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$ocrType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$ocrResult = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]

$extensions = [System.WindowsRuntimeSystemExtensions].GetMethods()
$asTask = $extensions | Where-Object {
    ($_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name.StartsWith('IAsyncOperation'))
} | Select-Object -First 1
$asAction = $extensions | Where-Object {
    ($_.Name -eq 'AsTask' -and !$_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction')
} | Select-Object -First 1

function Get-Result($Operation, [Type]$Type) {
    $task = $asTask.MakeGenericMethod($Type).Invoke($null, @($Operation))
    $task.GetAwaiter().GetResult()
}

function Read-Image($Stream) {
    $image = Get-Result ($decoder::CreateAsync($Stream)) $decoder
    $bitmap = Get-Result ($image.GetSoftwareBitmapAsync($pixelFormat::Bgra8, $alphaMode::Ignore)) $softwareBitmap
    try {
        $result = Get-Result ($engine.RecognizeAsync($bitmap)) $ocrResult
        foreach ($line in $result.Lines) {
            $words = @($line.Words | ForEach-Object { $_ })
            if ($words.Count -eq 0) { continue }
            $first = $words[0].BoundingRect
            $last = $words[-1].BoundingRect
            @{ text = $line.Text; x = $first.X; right = $last.Right; y = ($first.Y + $last.Y) / 2; h = $first.Height }
        }
    }
    finally {
        $bitmap.Dispose()
    }
}

$engine = $ocrType::TryCreateFromLanguage($language::new('zh-Hans-CN'))
if ($null -eq $engine) { throw 'Chinese (Simplified) Windows OCR is unavailable' }
$file = Get-Result ($storage::GetFileFromPathAsync($Path)) $storage
$pages = @()
if ($Pdf) {
    $document = Get-Result ($pdfDocument::LoadFromFileAsync($file)) $pdfDocument
    for ($index = 0; $index -lt [Math]::Min($document.PageCount, 5); $index++) {
        $page = $document.GetPage($index)
        $stream = $memoryStream::new()
        try {
            $options = $renderer::new()
            $scale = 2400 / [Math]::Max($page.Size.Width, $page.Size.Height)
            $options.DestinationWidth = [uint32][Math]::Max(1, [Math]::Round($page.Size.Width * $scale))
            $render = $asAction.Invoke($null, @($page.RenderToStreamAsync($stream, $options)))
            $null = $render.GetAwaiter().GetResult()
            $stream.Seek(0)
            $pages += @{ lines = @(Read-Image $stream) }
        }
        finally {
            $stream.Dispose()
            $page.Dispose()
        }
    }
}
else {
    $stream = Get-Result ($file.OpenReadAsync()) $fileStream
    try {
        $pages += @{ lines = @(Read-Image $stream) }
    }
    finally {
        $stream.Dispose()
    }
}
ConvertTo-Json -Compress -Depth 5 -InputObject $pages
