package main

import (
	"archive/zip"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

func exeDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "."
	}
	if p, err := filepath.EvalSymlinks(exe); err == nil {
		exe = p
	}
	return filepath.Dir(exe)
}

func fileExists(p string) bool {
	st, err := os.Stat(p)
	return err == nil && !st.IsDir()
}

func ensureDataDir(override string) (string, error) {
	dir := override
	if dir == "" {
		dir = defaultDataDir()
	}
	abs, err := filepath.Abs(dir)
	if err != nil {
		return "", err
	}
	return abs, os.MkdirAll(abs, 0o755)
}

// defaultDataDir 与程序同目录：整个包拷走即用，删目录即卸载。
// 装在只读位置（Program Files、/usr/lib）时用 --data 指到可写目录。
func defaultDataDir() string {
	return filepath.Join(exeDir(), "data")
}

// resolvePython 找自带解释器。顺序：显式参数 → 环境变量 → 程序目录 runtime。
// 绝不去 PATH 里找系统 Python——那正是要避免的依赖。
func resolvePython(override, dataDir string) (string, error) {
	if override != "" {
		if abs, err := filepath.Abs(override); err == nil {
			override = abs
		}
		if !fileExists(override) {
			return "", fmt.Errorf("解释器不存在：%s", override)
		}
		return override, nil
	}
	if v := os.Getenv("POTENTIAL_PYTHON"); v != "" {
		return v, nil
	}

	base := filepath.Join(exeDir(), "runtime", "python")
	var cands []string
	if runtime.GOOS == "windows" {
		cands = []string{filepath.Join(base, "python.exe")}
	} else {
		cands = []string{
			filepath.Join(base, "bin", "python3"),
			filepath.Join(base, "bin", "python"),
		}
	}
	for _, c := range cands {
		if fileExists(c) {
			return c, nil
		}
	}

	// Windows 的官方 embeddable 包是 zip，首次运行解到数据目录。
	if runtime.GOOS == "windows" {
		zipPath := filepath.Join(exeDir(), "runtime", "python.zip")
		if fileExists(zipPath) {
			return extractZipRuntime(zipPath, filepath.Join(dataDir, "runtime"))
		}
	}
	return "", fmt.Errorf(
		"找不到自带解释器：%s（开发时可用 --python 指定，或设 POTENTIAL_PYTHON）",
		strings.Join(cands, " / "),
	)
}

func extractZipRuntime(zipPath, target string) (string, error) {
	// 已经解过就直接用，避免每次启动都解一遍几十兆。
	if py := findPythonExe(target); py != "" {
		return py, nil
	}

	// 先解到 .tmp 再整体改名：中途被杀不会留下半个可用目录。
	tmp := target + ".tmp"
	_ = os.RemoveAll(tmp)
	if err := os.MkdirAll(tmp, 0o755); err != nil {
		return "", err
	}

	r, err := zip.OpenReader(zipPath)
	if err != nil {
		return "", fmt.Errorf("打开 %s 失败：%w", zipPath, err)
	}
	defer r.Close()

	root := tmp + string(os.PathSeparator)
	for _, f := range r.File {
		name := filepath.Clean(f.Name)
		if filepath.IsAbs(name) || strings.HasPrefix(name, "..") {
			continue // 防 zip 穿越
		}
		dst := filepath.Join(tmp, name)
		if !strings.HasPrefix(dst, root) && dst != tmp {
			continue
		}
		if f.FileInfo().IsDir() {
			if err := os.MkdirAll(dst, 0o755); err != nil {
				return "", err
			}
			continue
		}
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return "", err
		}
		src, err := f.Open()
		if err != nil {
			return "", err
		}
		out, err := os.OpenFile(dst, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o644)
		if err != nil {
			src.Close()
			return "", err
		}
		_, err = io.Copy(out, src)
		out.Close()
		src.Close()
		if err != nil {
			return "", err
		}
	}

	if findPythonExe(tmp) == "" {
		_ = os.RemoveAll(tmp)
		return "", fmt.Errorf("%s 里没有 python.exe", zipPath)
	}
	_ = os.RemoveAll(target)
	if err := os.Rename(tmp, target); err != nil {
		return "", err
	}

	py := findPythonExe(target)
	// embeddable 包默认没有 pip，可安装目录要先建出来，
	// 否则扩展以后往里 pip --target 会因为没有父目录而失败。
	if err := os.MkdirAll(filepath.Join(filepath.Dir(py), "Lib", "site-packages"), 0o755); err != nil {
		return "", err
	}
	if err := ensureEmbeddedSite(py); err != nil {
		return "", err
	}
	return py, nil
}

func findPythonExe(dir string) string {
	var found string
	filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err == nil && found == "" && !d.IsDir() && strings.EqualFold(d.Name(), "python.exe") {
			found = p
		}
		return nil
	})
	return found
}

// ensureEmbeddedSite 让 embeddable 解释器能找到 runtime/site-packages。
// _pth 文件由解释器自己读，改错会让解释器起不来，所以只在缺 import site 时追加。
func ensureEmbeddedSite(pythonExe string) error {
	dir := filepath.Dir(pythonExe)
	matches, _ := filepath.Glob(filepath.Join(dir, "python*._pth"))
	if len(matches) == 0 {
		return nil
	}
	pth := matches[0]
	data, err := os.ReadFile(pth)
	if err != nil {
		return err
	}
	text := string(data)
	if strings.Contains(text, "site-packages") {
		return nil
	}
	text = strings.TrimRight(text, "\r\n") +
		"\nLib\\site-packages\nimport site\n"
	return os.WriteFile(pth, []byte(text), 0o644)
}
