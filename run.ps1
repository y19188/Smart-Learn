param(
    [ValidateSet('ingest', 'serve', 'test', 'preview')]
    [string]$Action = 'serve',
    [ValidateRange(1, 65535)]
    [int]$Port = 8001
)

# 在已激活的 edu-rag-bj30 环境中运行。兼容项目内安装的解析依赖。
$previousPythonPath = $env:PYTHONPATH
$taskExitCode = 0
Push-Location $PSScriptRoot
try {
    $localDependencies = Join-Path $PSScriptRoot '.runtime-deps'
    if (Test-Path -LiteralPath $localDependencies) {
        $env:PYTHONPATH = $localDependencies + [IO.Path]::PathSeparator + $previousPythonPath
    }
    switch ($Action) {
        'ingest' { python -m app.offline.ingest }
        'preview' { python -m app.offline.ingest --dry-run }
        'serve' { python -m uvicorn app.main:app --host 127.0.0.1 --port $Port }
        'test' { python -m unittest discover -s tests -v }
    }
    $taskExitCode = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
exit $taskExitCode
