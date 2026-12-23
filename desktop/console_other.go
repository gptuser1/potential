//go:build !windows

package main

// 终端本来就是 UTF-8，无需处理。
func setupConsole() {}
