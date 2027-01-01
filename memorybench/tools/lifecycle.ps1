$ErrorActionPreference="Stop"
$ws=(Resolve-Path "$PSScriptRoot/../../../whimsync").Path
$targets=@($ws)
if($env:WHIMSYNC_HISTORY_ROOT){$targets+=(Resolve-Path $env:WHIMSYNC_HISTORY_ROOT).Path}
foreach($src in $targets){
 $name="wmb_lifecycle_"+[guid]::NewGuid().ToString("N")
 $line=(Get-Content "$ws/.env" |Where-Object {$_ -match "^DATABASE_URL="})
 $url=[UriBuilder]::new($line.Split("=",2)[1].Trim('"').Trim("'"))
 if($url.Host -notin @('localhost','127.0.0.1') -or $url.Port -ne 5432 -or $url.Query){throw 'Require local PostgreSQL'}
 $url.Path=$name
 docker exec whimsync-postgres createdb -U whimsync $name
 if($LASTEXITCODE -ne 0){throw "Database creation failed"}
 $previous=$env:DATABASE_URL
 Push-Location $src
 try{
 $env:DATABASE_URL=$url.Uri.AbsoluteUri
 git rev-parse HEAD
 git status --short -- packages/retrieval
 bun --no-env-file packages/db/src/migrate.ts
 if($LASTEXITCODE -ne 0){throw "Migration failed"}
 bun test ./packages/retrieval/src/__tests__
 if($LASTEXITCODE -ne 0){throw "Retrieval tests failed"}
 }finally{
 Pop-Location
 $env:DATABASE_URL=$previous
 }
}
