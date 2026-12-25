# Captures the real pages of the Windows installer, then uninstalls it again.
#
#   powershell -ExecutionPolicy Bypass -File scripts\guides\capture-windows-installer.ps1
#
# Build the installer first: npm run dist:win in client\desktop.
# The script stops if it finds an installed baskr, a baskr:// handler, or baskr
# user data. It installs to a neutral folder, so that no account name appears in
# the images, and never starts the installed app.
param(
    [string]$Setup = (Join-Path $PSScriptRoot '..\..\client\desktop\release\baskr-Client-Setup-0.2.0.exe'),
    [string]$OutDir = (Join-Path $PSScriptRoot '..\..\docs\guides\images\client'),
    [string]$InstallDir = 'C:\Apps\baskr'
)
$ErrorActionPreference = 'Stop'
$Setup = (Resolve-Path -LiteralPath $Setup).Path
New-Item -ItemType Directory -Force $OutDir | Out-Null
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path

Add-Type -AssemblyName System.Drawing
Add-Type -ReferencedAssemblies System.Drawing @'
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
public static class Win {
    delegate bool Callback(IntPtr window, IntPtr data);
    [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] static extern bool EnumWindows(Callback callback, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, Callback callback, IntPtr data);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr window);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessage(IntPtr window, int message, IntPtr size, StringBuilder text);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessage(IntPtr window, int message, IntPtr zero, string text);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr window, int message, IntPtr a, IntPtr b);
    [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr window, IntPtr target, uint flags);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr window, int name, out Rect value, int size);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out Rect value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();

    public static IntPtr Dialog(int[] processes) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, data) => {
            uint owner; GetWindowThreadProcessId(window, out owner);
            if (Array.IndexOf(processes, (int)owner) >= 0 && IsWindowVisible(window) && Class(window) == "#32770") { found = window; return false; }
            return true;
        }, IntPtr.Zero);
        return found;
    }
    public static List<IntPtr> Controls(IntPtr parent) {
        var list = new List<IntPtr>();
        EnumChildWindows(parent, (window, data) => { if (IsWindowVisible(window)) list.Add(window); return true; }, IntPtr.Zero);
        return list;
    }
    public static string Class(IntPtr window) { var text = new StringBuilder(64); GetClassName(window, text, 64); return text.ToString(); }
    public static string Text(IntPtr window) { var text = new StringBuilder(2048); SendMessage(window, 0x000D, (IntPtr)2048, text); return text.ToString(); }
    public static void SetText(IntPtr window, string text) { SendMessage(window, 0x000C, IntPtr.Zero, text); }
    public static void Click(IntPtr window) { PostMessage(window, 0x00F5, IntPtr.Zero, IntPtr.Zero); }
    public static void Save(IntPtr window, string file) {
        Rect outer, visible;
        GetWindowRect(window, out outer);
        DwmGetWindowAttribute(window, 9, out visible, Marshal.SizeOf(typeof(Rect)));
        using (var full = new Bitmap(outer.Right - outer.Left, outer.Bottom - outer.Top))
        using (var graphics = Graphics.FromImage(full)) {
            IntPtr target = graphics.GetHdc();
            PrintWindow(window, target, 2);
            graphics.ReleaseHdc(target);
            // Windows draws an invisible resize border around the frame.
            var frame = new Rectangle(visible.Left - outer.Left, visible.Top - outer.Top, visible.Right - visible.Left, visible.Bottom - visible.Top);
            using (var image = full.Clone(frame, full.PixelFormat)) image.Save(file, System.Drawing.Imaging.ImageFormat.Png);
        }
    }
}
'@
[void][Win]::SetProcessDPIAware()

function Get-Leftovers {
    $programs = [Environment]::GetFolderPath('Programs')
    $paths = @(
        'HKCU:\Software\Classes\baskr', 'HKLM:\Software\Classes\baskr', $InstallDir,
        "$env:APPDATA\baskr", "$env:APPDATA\baskr-desktop", "$env:LOCALAPPDATA\Programs\baskr", "$env:LOCALAPPDATA\Programs\baskr-desktop",
        "$env:ProgramFiles\baskr", "$programs\baskr.lnk", (Join-Path ([Environment]::GetFolderPath('Desktop')) 'baskr.lnk')
    ) | Where-Object { Test-Path -LiteralPath $_ }
    $entries = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
        Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -match '^baskr\b' } | ForEach-Object { $_.PSPath }
    @($paths) + @($entries) | Where-Object { $_ }
}

function Get-Dialog {
    # The installer may continue in a child process.
    $ids = @($process.Id) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.Id)" | ForEach-Object { $_.ProcessId })
    [Win]::Dialog([int[]]$ids)
}

function Wait-Control([string]$Pattern, [string]$Class = 'Button', [int]$Seconds = 60) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $script:dialog = Get-Dialog
        if ($dialog -ne [IntPtr]::Zero) {
            foreach ($control in [Win]::Controls($dialog)) {
                if ([Win]::Class($control) -eq $Class -and [Win]::Text($control) -match $Pattern -and [Win]::IsWindowEnabled($control)) { return $control }
            }
        }
        Start-Sleep -Milliseconds 200
    }
    throw "The installer did not show a $Class that matches '$Pattern'."
}

function Save-Page([string]$Name) {
    Start-Sleep -Milliseconds 400
    $texts = [Win]::Controls($dialog) | ForEach-Object { [Win]::Text($_) } | Where-Object { $_ }
    Write-Host "== $Name`n$($texts -join "`n")"
    if (($texts -join "`n") -match [regex]::Escape($env:USERNAME)) { throw "The page $Name shows the account name, so it was not captured." }
    [Win]::Save($dialog, (Join-Path $OutDir "$Name.png"))
}

$existing = @(Get-Leftovers)
if ($existing) { throw "baskr is already present, so nothing was changed:`n$($existing -join "`n")" }

$parent = Split-Path -Parent $InstallDir
$parentExisted = Test-Path -LiteralPath $parent
$process = Start-Process -FilePath $Setup -PassThru
try {
    $next = Wait-Control '^&?Next'
    # This page names the Windows account, so the guide describes it in text.
    [Win]::Click($next)

    $folder = Wait-Control '\\' 'Edit'
    [Win]::SetText($folder, $InstallDir)
    $install = Wait-Control '^&?Install$'
    Save-Page 'windows-installer-folder'
    [Win]::Click($install)

    $finish = Wait-Control '^&?Finish$' 'Button' 120
    Save-Page 'windows-installer-finish'
    # Clear "Run baskr", so that the app does not start and register its links.
    [Win]::Click((Wait-Control '^&?Run '))
    Start-Sleep -Milliseconds 300
    [Win]::Click($finish)
    [void]$process.WaitForExit(20000)
    Write-Host "Link handler registered by the installer: $(Test-Path 'HKCU:\Software\Classes\baskr')"
} finally {
    if (!$process.HasExited) { $process | Stop-Process -Force }
    $uninstaller = Join-Path $InstallDir 'Uninstall baskr.exe'
    if (Test-Path -LiteralPath $uninstaller) {
        # _?= keeps the uninstaller in place, so that -Wait covers all its work.
        Start-Process -FilePath $uninstaller -ArgumentList '/S', "_?=$InstallDir" -Wait
        Remove-Item -LiteralPath $uninstaller -Force -ErrorAction SilentlyContinue
        if (!(Get-ChildItem -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue }
    }
    if (!$parentExisted -and (Test-Path -LiteralPath $parent) -and !(Get-ChildItem -LiteralPath $parent -Force)) { Remove-Item -LiteralPath $parent -Force }
}
$left = @(Get-Leftovers)
if ($left) { throw "These were left behind:`n$($left -join "`n")" }
Write-Host 'baskr is uninstalled and nothing was left behind.'
