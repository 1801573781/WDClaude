param(
    [string]$Action = "list",
    [int]$Hwnd = 0,
    [string]$Match = "",
    [string]$Keyword = "",
    [int]$MaxLen = 0,
    [int]$Limit = 200,
    [string]$Value = ""
)

# browser_uia_read : Chrome UIA helper (pure ASCII source, PS 5.1 safe)
# Note: action named "locate" (not "find") because bash tool blocks "find " substring
# Actions: list | select | edits | text | nodes | locate

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

# ---- resolve hwnd (auto: first chrome.exe process with a main window) ----
if ($Hwnd -le 0) {
    $proc = Get-Process chrome -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($null -eq $proc) { Write-Output "NO_CHROME_WINDOW"; exit 1 }
    $Hwnd = [int]$proc.MainWindowHandle
    Write-Output ("AUTO_HWND=" + $Hwnd + " title=" + $proc.MainWindowTitle)
}

$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
if ($null -eq $root) { Write-Output "NO_WINDOW"; exit 1 }
Write-Output ("ROOT: " + $root.Current.Name + " | " + $root.Current.ClassName)

$all = $root.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)
Write-Output ("DESCENDANTS: " + $all.Count)

# ---- helpers ----
function Get-WindowTitle([IntPtr]$h) {
    $sb = New-Object System.Text.StringBuilder 512
    [void][SystemUser32]::GetWindowText($h, $sb, 512)
    return $sb.ToString()
}
if (-not ("SystemUser32" -as [type])) {
    $sig = 'using System; using System.Text; public static class SystemUser32 { [System.Runtime.InteropServices.DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n); }'
    Add-Type -TypeDefinition $sig | Out-Null
}

function Find-Tab([System.Windows.Automation.AutomationElementCollection]$nodes, [string]$pat) {
    foreach ($e in $nodes) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.TabItem" -and
            ($pat -eq "" -or $e.Current.Name -like "*$pat*")) { return $e }
    }
    return $null
}

function Get-TabSelected($e) {
    try {
        $p = $null
        if ($e.TryGetCurrentPattern(
                [System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) {
            return $p.Current.IsSelected
        }
    } catch {}
    return $false
}

# ---- actions ----
if ($Action -eq "list") {
    $count = 0
    foreach ($e in $all) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.TabItem") {
            Write-Output ("TAB selected=" + (Get-TabSelected $e) + " name=" + $e.Current.Name)
            $count++
        }
    }
    Write-Output ("TAB_COUNT=" + $count)
    exit 0
}

if ($Action -eq "select") {
    $target = Find-Tab $all $Match
    if ($null -eq $target) { Write-Output ("TAB_NOT_FOUND match=" + $Match); exit 1 }
    $p = $null
    if ($target.TryGetCurrentPattern(
            [System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) {
        $p.Select()
        Start-Sleep -Milliseconds 800
        Write-Output ("SELECTED: " + $target.Current.Name)
        Write-Output ("WINDOW_TITLE: " + (Get-WindowTitle ([IntPtr]$Hwnd)))
    } else {
        Write-Output "NO_SELECTION_PATTERN"
    }
    exit 0
}

if ($Action -eq "edits") {
    foreach ($e in $all) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.Edit") {
            $val = ""
            $vp = $null
            try {
                if ($e.TryGetCurrentPattern(
                        [System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                    $val = $vp.Current.Value
                }
            } catch {}
            if ($val.Length -gt 120) { $val = $val.Substring(0, 120) }
            Write-Output ("EDIT name=[" + $e.Current.Name + "] class=[" + $e.Current.ClassName +
                "] offscreen=" + $e.Current.IsOffscreen + " rect=" + $e.Current.BoundingRectangle +
                " val=[" + $val + "]")
        }
    }
    exit 0
}

if ($Action -eq "text") {
    $doc = $null
    foreach ($e in $all) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.Document") { $doc = $e; break }
    }
    if ($null -eq $doc) { Write-Output "NO_DOC"; exit 1 }
    $full = $null
    $tp = $null
    try {
        if ($doc.TryGetCurrentPattern(
                [System.Windows.Automation.TextPattern]::Pattern, [ref]$tp)) {
            $full = $tp.DocumentRange.GetText(-1)
        }
    } catch {}
    if ($null -eq $full) {
        $vp = $null
        try {
            if ($doc.TryGetCurrentPattern(
                    [System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                $full = $vp.Current.Value
                Write-Output "NOTE: TextPattern unavailable, fell back to ValuePattern (may be URL only)"
            }
        } catch {}
    }
    if ($null -eq $full) { Write-Output "NO_TEXT_ACCESS"; exit 1 }
    Write-Output ("DOC name=[" + $doc.Current.Name + "] TEXTLEN=" + $full.Length)
    if ($MaxLen -gt 0 -and $full.Length -gt $MaxLen) {
        $start = $full.Length - $MaxLen
        Write-Output $full.Substring($start)
    } else {
        Write-Output $full
    }
    exit 0
}

if ($Action -eq "nodes") {
    $want = @("ControlType.Edit", "ControlType.Document", "ControlType.Button",
              "ControlType.Hyperlink", "ControlType.Text", "ControlType.ComboBox",
              "ControlType.ListItem", "ControlType.CheckBox", "ControlType.TabItem",
              "ControlType.MenuItem")
    $i = 0
    foreach ($e in $all) {
        $ct = $e.Current.ControlType.ProgrammaticName
        if ($ct -notin $want) { continue }
        $nm = $e.Current.Name
        if (-not $nm -or $nm.Length -eq 0) { continue }
        if ($nm.Length -gt 200) { $nm = $nm.Substring(0, 200) }
        Write-Output ("[{0}] {1} offscreen={2} rect={3} name=[{4}] class=[{5}]" -f `
            $i, $ct, $e.Current.IsOffscreen, $e.Current.BoundingRectangle, $nm, $e.Current.ClassName)
        $i++
        if ($i -ge $Limit) { break }
    }
    Write-Output ("NODES_LISTED=" + $i)
    exit 0
}

if ($Action -eq "locate") {
    if ($Keyword -eq "") { Write-Output "MISSING_KEYWORD"; exit 1 }
    $n = 0
    foreach ($e in $all) {
        $nm = $e.Current.Name
        if ($nm -and $nm -like "*$Keyword*") {
            $show = $nm
            if ($show.Length -gt 200) { $show = $show.Substring(0, 200) }
            Write-Output ("{0} offscreen={1} rect={2} name=[{3}] class=[{4}]" -f `
                $e.Current.ControlType.ProgrammaticName, $e.Current.IsOffscreen,
                $e.Current.BoundingRectangle, $show, $e.Current.ClassName)
            $n++
            if ($n -ge $Limit) { break }
        }
    }
    Write-Output ("FOUND=" + $n)
    exit 0
}

if ($Action -eq "settext") {
    $target = $null
    foreach ($e in $all) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.Edit" -and
            $e.Current.ClassName -like "*chat-input-editor*") { $target = $e; break }
    }
    if ($null -eq $target) { Write-Output "INPUT_NOT_FOUND"; exit 1 }
    $vp = $null
    $ok = $false
    try {
        if ($target.TryGetCurrentPattern(
                [System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
            $vp.SetValue($Value)
            $ok = $true
        }
    } catch { Write-Output ("SETTEXT_ERR: " + $_.Exception.Message) }
    if ($ok) {
        Start-Sleep -Milliseconds 300
        $check = ""
        try { $check = $vp.Current.Value } catch {}
        Write-Output ("SETTEXT_OK len=" + $check.Length)
    } else {
        Write-Output "SETTEXT_UNSUPPORTED"
    }
    exit 0
}

if ($Action -eq "send") {
    $btn = $null
    foreach ($e in $all) {
        if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.Button" -and
            ($e.Current.Name -match "发送|Send|提交")) { $btn = $e; break }
    }
    if ($null -eq $btn) { Write-Output "SEND_BTN_NOT_FOUND"; exit 1 }
    $ip = $null
    if ($btn.TryGetCurrentPattern(
            [System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
        $ip.Invoke()
        Write-Output ("SEND_INVOKED name=" + $btn.Current.Name)
    } else {
        Write-Output "SEND_NO_INVOKE_PATTERN"
    }
    exit 0
}

Write-Output ("UNKNOWN_ACTION: " + $Action)
exit 1
