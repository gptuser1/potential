# Chaquopy 反射调用的类不能被裁剪
-keep class com.chaquo.python.** { *; }

# 保留 Application / Activity
-keep class com.potential.shell.ShellApp { *; }
-keep class com.potential.shell.MainActivity { *; }
