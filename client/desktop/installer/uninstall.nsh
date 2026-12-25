; The app registers baskr:// links for the current user when it starts, so the
; uninstaller has to remove them. Updates run the uninstaller too, and another
; copy of the app may own the links; both keep them.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    ReadRegStr $R0 HKCU "Software\Classes\baskr\shell\open\command" ""
    StrCpy $R1 '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
    StrLen $R2 $R1
    StrCpy $R3 $R0 $R2
    ${if} $R3 == $R1
      DeleteRegKey HKCU "Software\Classes\baskr"
    ${endIf}
  ${endIf}
!macroend
