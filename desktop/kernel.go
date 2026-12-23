package main

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"
)

type kernel struct {
	python    string
	kernelDir string
	dataDir   string
	capsPath  string
	builtin   string
	token     string
	version   string
	requested int

	port    int
	cmd     *exec.Cmd
	done    chan struct{}
	waitErr error
}

// start 起子进程并等到它自报端口。日志同时进终端和 launcher.log：
// 用户关掉终端后，日志是唯一还能查的东西。
func (k *kernel) start() error {
	logPath := filepath.Join(k.dataDir, "launcher.log")
	logFile, err := os.OpenFile(logPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return fmt.Errorf("打开日志失败：%w", err)
	}
	fmt.Fprintf(logFile, "\n--- %s ---\n", time.Now().Format("2006-01-02 15:04:05"))

	// -E 会忽略所有 PYTHON* 环境变量（含 PYTHONUTF8），所以 UTF-8 必须写成
	// 命令行开关，否则 Windows 上 stderr 按 cp936 编码，中文全是乱码。
	args := []string{
		"-E", "-s", "-B", "-X", "utf8", "launcher.py",
		"--port", strconv.Itoa(k.requested),
		"--data", k.dataDir,
		"--caps", k.capsPath,
		"--builtin", k.builtin,
		"--token", k.token,
		"--version", k.version,
	}

	cmd := exec.Command(k.python, args...)
	cmd.Dir = k.kernelDir
	// 这三条对内核进程本身不生效（-E 已屏蔽），留给扩展派生的子进程继承，
	// 让它们也走 UTF-8、不写用户目录、不落字节码。
	cmd.Env = append(os.Environ(),
		"PYTHONNOUSERSITE=1",
		"PYTHONUTF8=1",
		"PYTHONDONTWRITEBYTECODE=1",
	)
	setProcAttr(cmd)

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("启动解释器失败：%w", err)
	}
	k.cmd = cmd
	k.done = make(chan struct{})

	portCh := make(chan int, 1)
	var pumps sync.WaitGroup
	pumps.Add(2)
	go func() {
		defer pumps.Done()
		pump(stdout, os.Stdout, logFile, portCh)
	}()
	go func() {
		defer pumps.Done()
		pump(stderr, os.Stderr, logFile, nil)
	}()
	go func() {
		// 两条管道都读完之后才能 Wait，否则会提前关掉管道丢日志。
		pumps.Wait()
		k.waitErr = cmd.Wait()
		close(k.done)
	}()

	select {
	case p := <-portCh:
		k.port = p
		return nil
	case <-k.done:
		return fmt.Errorf("内核在就绪前退出（退出码或异常见 launcher.log）")
	case <-time.After(60 * time.Second):
		return fmt.Errorf("等待内核就绪超时")
	}
}

func pump(r io.Reader, w io.Writer, logFile io.Writer, portCh chan<- int) {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64*1024), 1<<20)
	for sc.Scan() {
		line := sc.Text()
		if portCh != nil && strings.HasPrefix(line, "port=") {
			if p, err := strconv.Atoi(strings.TrimPrefix(line, "port=")); err == nil {
				select {
				case portCh <- p:
				default:
				}
			}
		}
		fmt.Fprintln(w, line)
		fmt.Fprintln(logFile, line)
	}
}

// wait 一直等到子进程结束，返回它的退出错误。
func (k *kernel) wait() error {
	if k.done == nil {
		return nil
	}
	<-k.done
	return k.waitErr
}

func (k *kernel) stop() {
	if k.cmd == nil || k.cmd.Process == nil || k.done == nil {
		return
	}
	select {
	case <-k.done:
		return
	default:
	}
	_ = terminate(k.cmd.Process)
	select {
	case <-k.done:
	case <-time.After(5 * time.Second):
		_ = k.cmd.Process.Kill()
		<-k.done
	}
}
