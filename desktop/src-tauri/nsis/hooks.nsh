; AGY2-FundAdvisory NSIS Pre-Install Upgrade Hook
; Ensures any tray-minimized AGY2-FundAdvisory.exe and child agy2-engine.exe
; release file locks cleanly before overwrite-installing a new version.
; User private data under %LOCALAPPDATA%\AGY2_FundAdvisory is NEVER touched.

!macro NSIS_HOOK_PREINSTALL
  nsExec::ExecToLog 'taskkill /F /T /IM agy2-engine.exe'
  nsExec::ExecToLog 'taskkill /F /T /IM AGY2-FundAdvisory.exe'
  Sleep 400
!macroend
