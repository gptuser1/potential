// Potential 桌面启动器。
//
// 它只做四件事：定位自带解释器、起内核、把带令牌的地址打印出来、退出时带走子进程。
// 不做窗口、不做托盘、不做通知——页面由用户自己的浏览器打开。
package main

import (
	"crypto/rand"
	"embed"
	"encoding/hex"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
)

// 能力声明随程序携带，启动时落到数据目录再交给内核。
// 桌面没有通知、选择器、WebView，所以这些能力全关。
//
//go:embed caps.json
var capsFS embed.FS

// 构建时由 CI 注入：-ldflags "-X main.version=<git describe>"
var version = "desktop"

func main() {
	setupConsole()

	port := flag.Int("port", 31000, "内核监听端口")
	data := flag.String("data", "", "数据目录，缺省按系统规范位置")
	kernelDir := flag.String("kernel", "", "内核目录（含 launcher.py），缺省为程序目录下 kernel/")
	pythonBin := flag.String("python", "", "解释器路径（开发用），缺省用自带的 runtime")
	versionFlag := flag.String("version", version, "内核版本标识")
	flag.Parse()

	dataDir, err := ensureDataDir(*data)
	if err != nil {
		fail("数据目录不可用：%v", err)
	}

	kdir := *kernelDir
	if kdir == "" {
		kdir = filepath.Join(exeDir(), "kernel")
	}
	// 子进程的工作目录就是内核目录，路径必须是绝对路径，否则相对路径会叠两次。
	if abs, err := filepath.Abs(kdir); err == nil {
		kdir = abs
	}
	if !fileExists(filepath.Join(kdir, "launcher.py")) {
		fail("找不到内核：%s 下没有 launcher.py（用 --kernel 指定）", kdir)
	}

	py, err := resolvePython(*pythonBin, dataDir)
	if err != nil {
		fail("%v", err)
	}

	capsPath := filepath.Join(dataDir, "caps.json")
	caps, err := capsFS.ReadFile("caps.json")
	if err != nil {
		fail("内置能力声明读取失败：%v", err)
	}
	if err := os.WriteFile(capsPath, caps, 0o644); err != nil {
		fail("写入 caps.json 失败：%v", err)
	}

	token := newToken()
	k := &kernel{
		python:    py,
		kernelDir: kdir,
		dataDir:   dataDir,
		requested: *port,
		capsPath:  capsPath,
		builtin:   filepath.Join(exeDir(), "builtin"),
		token:     token,
		version:   *versionFlag,
	}
	if err := k.start(); err != nil {
		fmt.Fprintf(os.Stderr, "\n内核没能起来：%v\n", err)
		fmt.Fprintf(os.Stderr, "完整输出见 %s\n", filepath.Join(dataDir, "launcher.log"))
		os.Exit(1)
	}
	defer k.stop()

	fmt.Printf("\nPotential 启动器\n")
	fmt.Printf("解释器  %s\n", py)
	fmt.Printf("内核    %s\n", kdir)
	fmt.Printf("数据    %s\n", dataDir)
	if k.port != *port {
		fmt.Printf("端口    %d 被占用，改用 %d\n", *port, k.port)
	}
	fmt.Printf("地址    http://127.0.0.1:%d/?t=%s\n", k.port, token)
	fmt.Printf("退出    Ctrl+C\n\n")

	// 子进程先死时不要傻等：直接退出并说明原因。
	exitCh := make(chan error, 1)
	go func() { exitCh <- k.wait() }()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)

	select {
	case <-sigCh:
		fmt.Println("\n正在退出…")
	case err := <-exitCh:
		if err != nil {
			fmt.Fprintf(os.Stderr, "\n内核已退出：%v\n", err)
		} else {
			fmt.Println("\n内核已退出")
		}
	}
}

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}

func newToken() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		// 理论上不会发生；宁可退出也不发一个可预测的令牌。
		fail("生成访问令牌失败：%v", err)
	}
	return hex.EncodeToString(b)
}
