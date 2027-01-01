$ErrorActionPreference='Stop'
$mb=if ($env:MEMORYBENCH_ROOT) {$env:MEMORYBENCH_ROOT} else {"$PSScriptRoot/../../memorybench-ab"}
$env:PYTHONPATH=(Resolve-Path "$mb/src").Path
$env:PYTHONUTF8='1'
uv run --no-project --python 3.12 --with "$mb" python "$PSScriptRoot/run.py" @args
exit $LASTEXITCODE
