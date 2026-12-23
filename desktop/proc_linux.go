//go:build linux

package main

import (
	"os"
	"os/exec"
	"syscall"
)

// terminate 先礼后兵：SIGTERM 让 Python 走正常退出路径。
func terminate(p *os.Process) error {
	return p.Signal(syscall.SIGTERM)
}

// setProcAttr 让内核不成为孤儿：启动器被强杀时子进程跟着走。
func setProcAttr(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGKILL}
}
