package com.potential.shell

import android.app.Application

class ShellApp : Application() {
    override fun onCreate() {
        super.onCreate()
        // 通知渠道必须在任何通知发出前建好，放在这里最稳。
        // 建渠道是幂等的：已存在时重复调用不会重置用户改过的设置。
        Notifier.init(this)
        // 挂载卷的 SAF 桥：Python 侧 Volume 经它读写用户授权的目录
        MountBridge.init(this)
        // 原子宿主桥：选文件/选目录/分享/剪贴板等，Activity 就绪后再 attach
        HostBridge.init(this)
        // 在 Application 而非 Activity 启动：
        // Activity 会因配置变化重建，Application 只在进程创建时执行一次
        PyRuntime.startAsync(this)
    }
}
