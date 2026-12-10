use crate::Result;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

const USER_PATH: &str = r#"
$ErrorActionPreference = 'Stop'
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
try {
    $path = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $dir = $env:CLI_SWEEP_INSTALL_DIR
    if (($path -split ';') -notcontains $dir) {
        $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        if ($key.GetValueNames() -contains 'Path') { $kind = $key.GetValueKind('Path') }
        $next = if ($path) { $path.TrimEnd(';') + ';' + $dir } else { $dir }
        $key.SetValue('Path', $next, $kind)
    }
} finally { $key.Dispose() }
"#;

#[link(name = "user32")]
extern "system" {
    fn SendMessageTimeoutW(
        hwnd: isize,
        msg: u32,
        wparam: usize,
        lparam: isize,
        flags: u32,
        timeout: u32,
        result: *mut usize,
    ) -> isize;
}

pub fn install() -> Result<()> {
    let local = PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("Local AppData is unavailable.")?);
    let windows =
        PathBuf::from(env::var_os("SystemRoot").ok_or("Windows directory is unavailable.")?);
    if !local.is_absolute() || !windows.is_absolute() {
        return Err("Windows or Local AppData has an invalid path.".into());
    }
    let directory = local.join("Programs").join("CLI Sweep");
    fs::create_dir_all(&directory)?;
    let target = directory.join("cli-sweep.exe");
    let current = env::current_exe()?;
    if !current
        .to_string_lossy()
        .eq_ignore_ascii_case(&target.to_string_lossy())
    {
        let stage = directory.join(format!(".install-{}.exe", uuid::Uuid::new_v4()));
        let copied = fs::copy(&current, &stage).and_then(|_| fs::rename(&stage, &target));
        if let Err(error) = copied {
            let _ = fs::remove_file(&stage);
            return Err(format!(
                "Could not install {target:?}. Close CLI Sweep before reinstalling. {error}"
            )
            .into());
        }
    }
    let power_shell = windows.join("System32/WindowsPowerShell/v1.0/powershell.exe");
    let result = Command::new(power_shell)
        .args(["-NoProfile", "-NonInteractive", "-Command", USER_PATH])
        .env("CLI_SWEEP_INSTALL_DIR", &directory)
        .output()?;
    if !result.status.success() {
        return Err(format!(
            "Installed the executable but could not update user PATH: {}",
            String::from_utf8_lossy(&result.stderr)
        )
        .into());
    }
    let environment: Vec<u16> = "Environment".encode_utf16().chain([0]).collect();
    // Broadcast the environment change so Explorer refreshes PATH for new processes.
    unsafe {
        SendMessageTimeoutW(
            0xffff,
            0x001a,
            0,
            environment.as_ptr() as isize,
            0x0002,
            1000,
            std::ptr::null_mut(),
        )
    };
    println!("Installed {target:?}. Run cli-sweep to reopen it from a new terminal.");
    Ok(())
}
