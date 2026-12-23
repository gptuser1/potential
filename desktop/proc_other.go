//go:build !linux

package main

import (
	"os"
	"os/exec"
)

// terminate 在 Windows 上没有 SIGTERM，直接结束进程；
// 其他 Unix（macOS 等）仍用 SIGTERM。
func terminate(p *os.Process) error {
	return p.Kill()
}

// setProcAttr 无对应能力：macOS 没有 Pdeathsig，Windows 用 Job 对象，
// 第一版接受「启动器异常退出时可能留下内核进程」，再次启动会因端口占用而明确报错。
func setProcAttr(cmd *exec.Cmd) {}
