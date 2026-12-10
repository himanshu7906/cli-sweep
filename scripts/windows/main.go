// Windows terminal installer and launcher for the bundled CLI Sweep runtime.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"
)

//go:embed runtime.zip
var payload []byte

func extractRuntime(destination string) error {
	archive, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return err
	}
	for _, member := range archive.File {
		if strings.ContainsAny(member.Name, "/\\:") || member.Name == ".." || member.Name == "." || !member.Mode().IsRegular() {
			return fmt.Errorf("invalid runtime archive entry %q", member.Name)
		}
		source, err := member.Open()
		if err != nil {
			return err
		}
		err = writeFile(filepath.Join(destination, member.Name), source)
		source.Close()
		if err != nil {
			return err
		}
	}
	return nil
}

func writeFile(path string, source io.Reader) error {
	target, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(target, source)
	closeErr := target.Close()
	if copyErr != nil {
		return copyErr
	}
	return closeErr
}

func runtimeCommand(runtime string, args ...string) *exec.Cmd {
	return exec.Command(filepath.Join(runtime, "python.exe"), append([]string{"-I", filepath.Join(runtime, "cli-sweep.pyz")}, args...)...)
}

func installRuntime(root, runtime string) error {
	if _, err := os.Stat(runtime); err == nil {
		probe := runtimeCommand(runtime, "--help")
		return probe.Run()
	} else if !os.IsNotExist(err) {
		return err
	}
	stage, err := os.MkdirTemp(root, ".runtime-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	if err := extractRuntime(stage); err != nil {
		return err
	}
	probe := runtimeCommand(stage, "--help")
	if output, err := probe.CombinedOutput(); err != nil {
		return fmt.Errorf("bundled CLI failed to start: %w\n%s", err, output)
	}
	return os.Rename(stage, runtime)
}

func copyLauncher(root, executable, target string) error {
	source, err := os.Open(executable)
	if err != nil {
		return err
	}
	defer source.Close()
	stage, err := os.MkdirTemp(root, ".launcher-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	temporary := filepath.Join(stage, "cli-sweep.exe")
	if err := writeFile(temporary, source); err != nil {
		return err
	}
	return os.Rename(temporary, target)
}

func updateUserPath(root string) error {
	systemRoot := os.Getenv("SystemRoot")
	if !filepath.IsAbs(systemRoot) {
		return fmt.Errorf("Windows system directory is unavailable")
	}
	script := `
$ErrorActionPreference = 'Stop'
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
try {
    $existing = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $location = $env:CLI_SWEEP_INSTALL_DIR
    if (($existing -split ';') -notcontains $location) {
        $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        if ($key.GetValueNames() -contains 'Path') { $kind = $key.GetValueKind('Path') }
        $next = if ($existing) { $existing.TrimEnd(';') + ';' + $location } else { $location }
        $key.SetValue('Path', $next, $kind)
    }
} finally { $key.Dispose() }
`
	shell := filepath.Join(systemRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	command := exec.Command(shell, "-NoProfile", "-NonInteractive", "-Command", script)
	command.Env = append(os.Environ(), "CLI_SWEEP_INSTALL_DIR="+root)
	if output, err := command.CombinedOutput(); err != nil {
		return fmt.Errorf("could not update user PATH: %w\n%s", err, output)
	}
	// Tell Explorer to refresh its environment for newly opened terminals.
	const hwndBroadcast, wmSettingChange, smtoAbortIfHung = 0xffff, 0x001a, 0x0002
	environment, err := syscall.UTF16PtrFromString("Environment")
	if err != nil {
		return err
	}
	notify := syscall.NewLazyDLL("user32.dll").NewProc("SendMessageTimeoutW")
	notify.Call(hwndBroadcast, wmSettingChange, 0, uintptr(unsafe.Pointer(environment)), smtoAbortIfHung, 1000, 0)
	return nil
}

func run() error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	local := os.Getenv("LOCALAPPDATA")
	if !filepath.IsAbs(local) {
		return fmt.Errorf("Windows local app data directory is unavailable")
	}
	root := filepath.Join(local, "Programs", "CLI Sweep")
	target := filepath.Join(root, "cli-sweep.exe")
	sum := sha256.Sum256(payload)
	runtime := filepath.Join(root, fmt.Sprintf("runtime-%x", sum))
	if !strings.EqualFold(filepath.Clean(executable), target) {
		fmt.Println("Installing CLI Sweep for your user account...")
		if err := os.MkdirAll(root, 0700); err != nil {
			return err
		}
		if err := installRuntime(root, runtime); err != nil {
			return err
		}
		if err := copyLauncher(root, executable, target); err != nil {
			return err
		}
		fmt.Printf("Installed %s\n", target)
		if err := updateUserPath(root); err != nil {
			return err
		}
		fmt.Println("To reopen, run cli-sweep in a new PowerShell window.")
		if len(os.Args) == 2 && os.Args[1] == "--install-only" {
			return nil
		}
	}
	command := runtimeCommand(runtime, os.Args[1:]...)
	command.Stdin, command.Stdout, command.Stderr = os.Stdin, os.Stdout, os.Stderr
	return command.Run()
}

func main() {
	if err := run(); err != nil {
		if child, ok := err.(*exec.ExitError); ok {
			os.Exit(child.ExitCode())
		}
		fmt.Fprintln(os.Stderr, "cli-sweep:", err)
		os.Exit(1)
	}
}
