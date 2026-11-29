; NSIS hooks for DharaSetup (per-user install).
; Keeps user data (%LOCALAPPDATA%\Dhara: database, backups, settings) on uninstall unless the user opts out.
; Optional Gemma terms marker (convenience only — main process is source of truth).

!include /NONFATAL "${PROJECT_DIR}\scripts\gemma-terms-hash.nsh"

!macro customInit
  ; Stop any running Dhara / bundled Postgres / Python from a previous install so files are not locked.
  IfFileExists "$INSTDIR\resources\helpers\stop-dhara-processes.ps1" 0 +2
    nsExec::Exec 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\resources\helpers\stop-dhara-processes.ps1" -Root "$INSTDIR"'
!macroend

!macro customInstall
  ; Assisted install/upgrade: write HKCU marker with current hash (silent skips).
  ; Missing/wrong marker is OK — in-app dialog handles acceptance.
  IfSilent skip_gemma_marker
!ifdef GEMMA_TERMS_HASH
  DetailPrint "Recording Gemma terms marker (convenience)"
  WriteRegStr HKCU "Software\Dhara" "GemmaTermsHash" "${GEMMA_TERMS_HASH}"
!endif
  skip_gemma_marker:
  ; First launch runs the in-app dependency setup wizard (see dependency-manager).
  WriteRegDWORD HKCU "Software\Dhara" "NeedsDependencySetup" 1
!macroend

!macro customUnInit
  IfFileExists "$INSTDIR\resources\helpers\stop-dhara-processes.ps1" 0 +2
    nsExec::Exec 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\resources\helpers\stop-dhara-processes.ps1" -Root "$INSTDIR"'
!macroend

!macro customUnInstall
  ; Remove convenience Gemma marker (acceptance file in userData is separate).
  DeleteRegValue HKCU "Software\Dhara" "GemmaTermsHash"
  DeleteRegKey /ifempty HKCU "Software\Dhara"

  ; Silent uninstalls (including upgrades) always keep data.
  IfSilent keep_data

  MessageBox MB_YESNO|MB_ICONQUESTION \
    "Keep your Dhara catalogue data, backups and settings on this PC?$\r$\n$\r$\nChoose Yes to keep them (recommended — they are used again if you reinstall).$\r$\nChoose No to permanently delete %LOCALAPPDATA%\Dhara, including all backups." \
    IDYES keep_data IDNO wipe_data

  wipe_data:
    DetailPrint "Removing Dhara user data"
    SetShellVarContext current
    RMDir /r "$LOCALAPPDATA\Dhara"
    Goto done_uninst

  keep_data:
    DetailPrint "Keeping Dhara user data in $LOCALAPPDATA\Dhara"

  done_uninst:
!macroend
