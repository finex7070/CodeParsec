# Command line of CodeParsec for PowerShell, which cannot run the Bash script next to it.
# No param block on purpose: every argument reaches the engine as typed.
$cpHome = if ($env:CODEPARSEC_HOME) { $env:CODEPARSEC_HOME } else { Join-Path $HOME '.codeparsec' }
$cpPy = @("$cpHome/venv/Scripts/python.exe", "$cpHome/venv/bin/python") | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $cpPy) {
  foreach ($candidate in 'python3', 'python', 'py') {
    if (-not (Get-Command $candidate -CommandType Application -ErrorAction Ignore)) { continue }
    & $candidate -c 'import sys; sys.exit(sys.version_info < (3, 11))' *> $null
    if ($LASTEXITCODE -eq 0) { $cpPy = $candidate; break }
  }
}
if (-not $cpPy) {
  [Console]::Error.WriteLine('CodeParsec: no Python 3.11 or newer found.')
  exit 1
}

# PowerShell changes three things on the way into a script; the typed line says how to undo them, so the engine
# gets what a program would get: a,b becomes an array, -p:X=Y becomes two arguments, the first -- disappears.
$cpArgs = [Collections.Generic.List[string]]::new()
try {
  $cpTyped = $MyInvocation.Line.Substring($MyInvocation.OffsetInLine - 1)
  $cpAst = [Management.Automation.Language.Parser]::ParseInput($cpTyped, [ref]$null, [ref]$null)
  $cpCall = $cpAst.Find({ $args[0] -is [Management.Automation.Language.CommandAst] }, $true)
  $cpNext = 0
  $cpDashes = $false
  $cpEnd = -1                              # where the word before ended: without a gap both belong together
  foreach ($word in @($cpCall.CommandElements | Select-Object -Skip 1)) {
    if (-not $cpDashes -and $word.Extent.Text -eq '--') { $cpArgs.Add('--'); $cpDashes = $true; continue }
    if ($cpNext -ge $args.Count) { throw 'mismatch' }
    $value = $args[$cpNext++]
    $glued = $word.Extent.StartOffset -eq $cpEnd
    $cpEnd = $word.Extent.EndOffset
    if ($glued) { $cpArgs[$cpArgs.Count - 1] += $value -join ','; continue }
    if ($word -is [Management.Automation.Language.CommandParameterAst] -and $word.Argument) {
      if ($cpNext -ge $args.Count) { throw 'mismatch' }
      $cpArgs.Add("$value$($args[$cpNext++] -join ',')")
    }
    elseif ($word -is [Management.Automation.Language.ArrayLiteralAst]) { $cpArgs.Add($value -join ',') }
    else { foreach ($v in @($value)) { $cpArgs.Add("$v") } }       # an array in a variable: one argument each
  }
  if ($cpNext -ne $args.Count) { throw 'mismatch' }
} catch {                                  # called in an unusual way: pass on what came
  $cpArgs.Clear()
  foreach ($value in $args) { foreach ($v in @($value)) { $cpArgs.Add("$v") } }
}
$cpOld = $env:PYTHONPATH, $env:PYTHONUTF8, [Console]::OutputEncoding
$OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
  $env:PYTHONPATH = Join-Path (Split-Path -Parent $PSScriptRoot) 'lib'
  $env:PYTHONUTF8 = '1'
  try { [Console]::OutputEncoding = $OutputEncoding } catch { }      # without a console there is nothing to set
  if ($MyInvocation.ExpectingInput) { $input | & $cpPy -m codeparsec.engine.cli @cpArgs }
  else { & $cpPy -m codeparsec.engine.cli @cpArgs }
  $cpCode = $LASTEXITCODE
} finally {
  $env:PYTHONPATH, $env:PYTHONUTF8 = $cpOld[0], $cpOld[1]
  try { [Console]::OutputEncoding = $cpOld[2] } catch { }
}
exit $cpCode
