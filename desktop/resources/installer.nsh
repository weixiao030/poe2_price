!ifndef POE_CUSTOM_INSTALLER_NSH
!define POE_CUSTOM_INSTALLER_NSH

; Custom NSIS hooks for POE Price Patch:
; 1. Replace PowerShell-based process detection with Unicode nsProcess so systems
;    with broken .NET Framework / Windows PowerShell never hang or fail.
; 2. Fix cross-drive upgrades (e.g. installed on D:\ while %TEMP% is on C:\),
;    where electron-builder's default un.atomicRMDir Rename fails with Win32
;    ERROR_NOT_SAME_DEVICE and aborts with exit code 2.
; 3. Recover automatically when upgrading legacy (<1.2.3) cross-drive installs or
;    when old files have read-only attributes / transient AV locks, and show a
;    clear Chinese guide if files remain genuinely locked or lack permissions.

!macro _POE_ENSURE_APP_CLOSED
  Push $0
  Push $1
  Push $R0
  Push $R1

  ${if} ${isUpdated}
    Sleep 300
  ${endif}

  ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
  ${if} $R0 == 0
    ${if} ${isUpdated}
      Sleep 1000
      ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
      ${if} $R0 != 0
        Goto _poe_app_closed
      ${endif}
      Goto _poe_do_stop
    ${endif}

    ${IfNot} ${Silent}
      MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "$(appRunning)" /SD IDOK IDOK _poe_do_stop
      ${nsProcess::Unload}
      Pop $R1
      Pop $R0
      Pop $1
      Pop $0
      Quit
    ${endif}

    _poe_do_stop:
    DetailPrint "$(appClosing)"
    ${nsProcess::CloseProcess} "${APP_EXECUTABLE_FILENAME}" $0
    Sleep 500

    StrCpy $R1 0
    _poe_close_loop:
      IntOp $R1 $R1 + 1
      ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
      ${if} $R0 != 0
        Goto _poe_app_closed
      ${endif}

      Sleep 800
      ${nsProcess::KillProcess} "${APP_EXECUTABLE_FILENAME}" $0
      Sleep 400
      ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
      ${if} $R0 != 0
        Goto _poe_app_closed
      ${endif}

      ${if} $R1 > 2
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY _poe_close_loop
        ${nsProcess::Unload}
        Pop $R1
        Pop $R0
        Pop $1
        Pop $0
        Quit
      ${else}
        Sleep 1000
        Goto _poe_close_loop
      ${endif}
  ${endif}

  _poe_app_closed:
  ${nsProcess::Unload}
  Pop $R1
  Pop $R0
  Pop $1
  Pop $0
!macroend

!macro _POE_CLEAR_READONLY_IF_APP_DIR _DIR
  ${if} "${_DIR}" != ""
    ${if} ${FileExists} "${_DIR}\resources\app.asar"
    ${orIf} ${FileExists} "${_DIR}\${APP_EXECUTABLE_FILENAME}"
      nsExec::ExecToStack '"$SYSDIR\attrib.exe" -R "${_DIR}\*.*" /S /D'
      Pop $0
      Pop $0
    ${endif}
  ${endif}
!macroend

!macro customCheckAppRunning
  !insertmacro _POE_ENSURE_APP_CLOSED

  !ifndef BUILD_UNINSTALLER
    ; Proactively uninstall legacy (<1.2.3) cross-volume installations without --updated
    ; so their old uninstaller skips cross-drive Rename ($INSTDIR -> C:\...\Temp)
    ; and avoids the 5-second retry loop and false "cannot be closed" / ": 2" errors.
    ; AppData is always preserved via /KEEP_APP_DATA (deleteAppDataOnUninstall is false).
    Push $0
    Push $1
    Push $2
    Push $3
    Push $4
    Push $5
    Push $6
    Push $7
    Push $R0

    ReadRegStr $1 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" "CrossVolSafe"
    ${if} $1 != "1"
      ReadRegStr $2 SHELL_CONTEXT "${UNINSTALL_REGISTRY_KEY}" "UninstallString"
      ${if} $2 != ""
        !insertmacro GetInQuotes $3 "$2"
        ReadRegStr $4 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" "InstallLocation"
        ${if} $4 == ""
        ${andIf} $3 != ""
          Push $3
          Call GetFileParent
          Pop $4
        ${endif}

        ${if} $4 != ""
        ${andIf} $3 != ""
          StrCpy $5 $4 2
          StrCpy $6 $PLUGINSDIR 2
          ${if} $5 != ""
          ${andIf} $6 != ""
          ${andIf} $5 != $6
            DetailPrint "Detected legacy cross-drive installation ($4 vs $PLUGINSDIR); running safe cleanup."
            !insertmacro _POE_CLEAR_READONLY_IF_APP_DIR "$4"
            ${if} $installMode == "CurrentUser"
              StrCpy $7 "/currentuser"
            ${else}
              StrCpy $7 "/allusers"
            ${endif}
            ClearErrors
            CopyFiles /SILENT /FILESONLY "$3" "$PLUGINSDIR\legacy-uninstaller.exe"
            ${if} ${FileExists} "$PLUGINSDIR\legacy-uninstaller.exe"
              ClearErrors
              ExecWait '"$PLUGINSDIR\legacy-uninstaller.exe" /S /KEEP_APP_DATA $7 _?=$4' $R0
              IfErrors 0 +3
                ClearErrors
                ExecWait '"$3" /S /KEEP_APP_DATA $7 _?=$4' $R0
            ${else}
              ClearErrors
              ExecWait '"$3" /S /KEEP_APP_DATA $7 _?=$4' $R0
            ${endif}
          ${endif}
        ${endif}
      ${endif}
    ${endif}

    Pop $R0
    Pop $7
    Pop $6
    Pop $5
    Pop $4
    Pop $3
    Pop $2
    Pop $1
    Pop $0
  !endif
!macroend

!ifndef BUILD_UNINSTALLER
!macro customInstall
  WriteRegStr SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" "CrossVolSafe" "1"
!macroend

!macro _POE_HANDLE_UNINSTALL_RESULT _REG_CTX
  IfErrors 0 _poe_check_code_${_REG_CTX}
    DetailPrint "Uninstall was not successful. Not able to launch uninstaller!"
    Goto _poe_done_${_REG_CTX}

  _poe_check_code_${_REG_CTX}:
  ${if} $R0 == 0
    Goto _poe_done_${_REG_CTX}
  ${endif}

  DetailPrint "Old uninstaller returned $R0; attempting fallback uninstall without cross-drive rename."
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4

  ${nsProcess::KillProcess} "${APP_EXECUTABLE_FILENAME}" $0
  ${nsProcess::Unload}
  Sleep 500

  StrCpy $2 ""
  StrCpy $3 ""
  StrCpy $4 ""
  !insertmacro readReg $2 "${_REG_CTX}" "${UNINSTALL_REGISTRY_KEY}" UninstallString
  ${if} $2 != ""
    !insertmacro GetInQuotes $3 "$2"
  ${endif}
  !insertmacro readReg $4 "${_REG_CTX}" "${INSTALL_REGISTRY_KEY}" InstallLocation
  ${if} $4 == ""
  ${andIf} $3 != ""
    Push $3
    Call GetFileParent
    Pop $4
  ${endif}

  !insertmacro _POE_CLEAR_READONLY_IF_APP_DIR "$4"

  ${if} $installMode == "CurrentUser"
  ${orIf} "${_REG_CTX}" == "HKEY_CURRENT_USER"
    StrCpy $1 "/currentuser"
  ${else}
    StrCpy $1 "/allusers"
  ${endif}

  ${if} $4 != ""
    ${if} ${FileExists} "$PLUGINSDIR\old-uninstaller.exe"
      ClearErrors
      ExecWait '"$PLUGINSDIR\old-uninstaller.exe" /S /KEEP_APP_DATA $1 _?=$4' $R0
      IfErrors 0 _poe_after_retry_${_REG_CTX}
    ${endif}
    ${if} $3 != ""
      ClearErrors
      ExecWait '"$3" /S /KEEP_APP_DATA $1 _?=$4' $R0
    ${endif}
  ${endif}

  _poe_after_retry_${_REG_CTX}:
  ${if} $R0 == 0
    Pop $4
    Pop $3
    Pop $2
    Pop $1
    Pop $0
    Goto _poe_done_${_REG_CTX}
  ${endif}

  ; Last-resort cleanup only if $4 is verified to be our app directory
  ${if} $4 != ""
    ${if} ${FileExists} "$4\resources\app.asar"
    ${orIf} ${FileExists} "$4\${APP_EXECUTABLE_FILENAME}"
      SetOutPath $TEMP
      RMDir /r "$4"
      Sleep 300
      ${ifNot} ${FileExists} "$4\${APP_EXECUTABLE_FILENAME}"
        ${if} "${_REG_CTX}" == "HKEY_CURRENT_USER"
          DeleteRegKey HKCU "${UNINSTALL_REGISTRY_KEY}"
          DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}"
        ${else}
          DeleteRegKey SHELL_CONTEXT "${UNINSTALL_REGISTRY_KEY}"
          DeleteRegKey SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}"
        ${endif}
        StrCpy $R0 0
        Pop $4
        Pop $3
        Pop $2
        Pop $1
        Pop $0
        Goto _poe_done_${_REG_CTX}
      ${endif}
    ${endif}
  ${endif}

  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0

  MessageBox MB_OK|MB_ICONEXCLAMATION "无法自动移除旧版本文件（退出码：$R0），通常是旧版仍在运行、文件被安全软件占用或安装目录权限不足。$\r$\n$\r$\n请按以下步骤处理（不会丢失配置与游戏还原备份）：$\r$\n1. 右键右下角托盘图标完全退出「POE 物价补丁」，或在任务管理器结束 ${APP_EXECUTABLE_FILENAME}；$\r$\n2. 若旧版安装在 Program Files，请右键本安装包选择「以管理员身份运行」；$\r$\n3. 或先在 Windows「已安装的应用」中手动卸载旧版后重新运行安装程序。" /SD IDOK
  DetailPrint "Uninstall was not successful. Uninstaller error code: $R0."
  SetErrorLevel 2
  Quit

  _poe_done_${_REG_CTX}:
!macroend

!macro customUnInstallCheck
  !insertmacro _POE_HANDLE_UNINSTALL_RESULT SHELL_CONTEXT
!macroend

!macro customUnInstallCheckCurrentUser
  !insertmacro _POE_HANDLE_UNINSTALL_RESULT HKEY_CURRENT_USER
!macroend
!endif

!ifdef BUILD_UNINSTALLER
!macro customRemoveFiles
  Push $0
  Push $1
  Push $2
  Push $R1

  !insertmacro _POE_CLEAR_READONLY_IF_APP_DIR "$INSTDIR"

  StrCpy $1 $INSTDIR 2
  StrCpy $2 $PLUGINSDIR 2

  ${if} ${isUpdated}
  ${andIf} $1 != ""
  ${andIf} $1 == $2
    ; Same drive: safe to use atomic rename into $PLUGINSDIR with one transient-lock retry.
    StrCpy $R1 0
    _poe_atomic_retry:
      IntOp $R1 $R1 + 1
      CreateDirectory "$PLUGINSDIR\old-install"
      Push ""
      Call un.atomicRMDir
      Pop $R0

      ${if} $R0 != 0
        DetailPrint "File is busy (attempt $R1): $R0"
        Push ""
        Call un.restoreFiles
        Pop $0
        ${if} $R1 < 3
          Sleep 600
          Goto _poe_atomic_retry
        ${endif}
        Pop $R1
        Pop $2
        Pop $1
        Pop $0
        Abort `Can't rename "$INSTDIR" to "$PLUGINSDIR\old-install".`
      ${endif}

    SetOutPath $TEMP
    RMDir /r "$INSTDIR"
  ${else}
    ; Cross-drive upgrade (e.g. D:\ vs C:\Temp) or manual uninstall:
    ; Do NOT call Rename across volumes (MoveFile fails with ERROR_NOT_SAME_DEVICE).
    SetOutPath $TEMP
    StrCpy $R1 0
    _poe_direct_remove_loop:
      IntOp $R1 $R1 + 1
      RMDir /r "$INSTDIR"
      ${ifNot} ${FileExists} "$INSTDIR\${APP_EXECUTABLE_FILENAME}"
        Goto _poe_direct_remove_done
      ${endif}
      ${if} $R1 < 4
        Sleep 600
        Goto _poe_direct_remove_loop
      ${endif}
      Pop $R1
      Pop $2
      Pop $1
      Pop $0
      Abort `Can't remove busy application executable in "$INSTDIR".`

    _poe_direct_remove_done:
  ${endif}

  Pop $R1
  Pop $2
  Pop $1
  Pop $0
!macroend
!endif

!endif
