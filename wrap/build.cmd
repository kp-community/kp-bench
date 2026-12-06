@echo off
rem Builds kpshot.dll (renderer wrapper) and kpshot_opengl32.dll (OpenGL proxy), both 32-bit, with the MSVC x86 compiler and the Windows SDK.
rem
rem Settings (environment variables; each has a default found automatically):
rem   VCT    the MSVC tools folder, e.g. ...\VC\Tools\MSVC\14.44.35207   (default: newest under Visual Studio 2022 / 2019)
rem   WSDK   the Windows SDK root, e.g. C:\Program Files (x86)\Windows Kits\10
rem   WV     the SDK version folder, e.g. 10.0.26100.0                   (default: newest installed)
rem
rem Usage: wrap\build.cmd            writes wrap\kpshot.dll and wrap\kpshot_opengl32.dll
setlocal enabledelayedexpansion
set "HERE=%~dp0"
set "PF=%ProgramFiles(x86)%"
if "%PF%"=="" set "PF=%ProgramFiles%"

if "%VCT%"=="" (
  for %%P in ("%PF%" "%ProgramW6432%" "%ProgramFiles%") do for %%Y in (2019 2022) do for %%E in (BuildTools Community Professional Enterprise) do (
    if exist "%%~P\Microsoft Visual Studio\%%Y\%%E\VC\Tools\MSVC" (
      for /d %%V in ("%%~P\Microsoft Visual Studio\%%Y\%%E\VC\Tools\MSVC\*") do set "VCT=%%~fV"
    )
  )
)
if "%WSDK%"=="" set "WSDK=%PF%\Windows Kits\10"
if "%WV%"=="" (
  if exist "%WSDK%\Include" for /d %%V in ("%WSDK%\Include\10.*") do set "WV=%%~nxV"
)
if not exist "%VCT%\bin\Hostx64\x86\cl.exe" if not exist "%VCT%\bin\Hostx86\x86\cl.exe" (
  echo build.cmd: no MSVC x86 compiler found under "%VCT%". Set VCT, WSDK and WV. 1>&2
  exit /b 1
)
set "HOSTDIR=Hostx64"
if not exist "%VCT%\bin\Hostx64\x86\cl.exe" set "HOSTDIR=Hostx86"
set "PATH=%VCT%\bin\%HOSTDIR%\x86;%VCT%\bin\%HOSTDIR%\x64;%WSDK%\bin\%WV%\x64;%PATH%"
set "INCLUDE=%VCT%\include;%WSDK%\Include\%WV%\ucrt;%WSDK%\Include\%WV%\um;%WSDK%\Include\%WV%\shared"
set "LIB=%VCT%\lib\x86;%WSDK%\Lib\%WV%\ucrt\x86;%WSDK%\Lib\%WV%\um\x86"

pushd "%HERE%"
cl /nologo /LD /O2 /W3 /D WIN32 /D _CRT_SECURE_NO_WARNINGS /Fe:kpshot.dll /Fo:kpshot.obj kpshot.c /link /def:kpshot.def opengl32.lib user32.lib winmm.lib
if errorlevel 1 goto fail
cl /nologo /LD /O2 /W3 /D WIN32 /D _CRT_SECURE_NO_WARNINGS /Fe:kpshot_opengl32.dll /Fo:kpshot_gl.obj kpshot_gl.c /link user32.lib gdi32.lib winmm.lib
if errorlevel 1 goto fail
del /q *.obj *.exp *.lib 2>nul
popd
exit /b 0
:fail
popd
exit /b 1
