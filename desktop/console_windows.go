//go:build windows

package main

import "syscall"

var procSetConsoleOutputCP = syscall.NewLazyDLL("kernel32.dll").NewProc("SetConsoleOutputCP")

// setupConsole 把控制台切到 UTF-8（代码页 65001）。
// 不做这一步，中文地址与提示在默认 cp936 控制台里是乱码。
func setupConsole() {
	_, _, _ = procSetConsoleOutputCP.Call(65001)
}
