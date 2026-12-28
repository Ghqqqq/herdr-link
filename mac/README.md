# Herdr Link 2.3  ·  Mac 与 Safari

本机已安装，不需要再次运行安装命令。这个源码包没有登录信息、私网身份、设备授权、SSH 密钥或个人用量缓存。原生 iOS 工程单独提供。

## 构建

在配备 Xcode、Go 1.27.5 的 Apple 芯片 Mac 上，从源码包根目录执行以下命令。

```sh
/bin/zsh phone/build.zsh
```

产物位于 `phone/bin/Herdr Link.app`，本机使用临时签名。启动需已配置 Herdr 0.9.5、Homebrew Python 3、本机首页和同一用户的授权信息。代码固定使用 `/opt/homebrew/bin/herdr` 和 `/opt/homebrew/bin/python3`。没有安装守护任务。保留 `ts_omit_peerapiserver` 编译选项，避免在 macOS 内核中启用额外的 PeerAPI 监听。Swift 和 Go 的控制通道只使用父子进程的管道。

## 私网边界

SSH 和触屏服务分别使用 tsnet 虚拟网络的 TCP 22 和 80。原生 App 经当前已授权连接明确选中本地网站后，另向同一设备开放临时的 tsnet 预览入口。它要求设备身份和单次预览票据，使用独立端口并固定到一个回环服务。没有使用系统 TCP 监听器，不对应局域网或公网端口。HTTP 只接受本节点的地址，并按连接的真实来源进行 Tailscale WhoIs 查询，复核同一用户、授权设备 ID 和过期时间。浏览器还要满足同源条件。原生 App 使用请求标识，设备授权仍不可省略。暂停和撤销会断开现有会话。Tailscale 提供隧道加密，网页自身使用 HTTP。不要改为监听 Mac 局域网地址，不要公开转发该服务。

`desk/phone_api.py` 通过父进程提供的管道处理消息。它对操作、目标和尺寸做检查，使用 Herdr 提供的单终端控制流，不调用强制接管。会话输出不落盘。用量页只返回匿名的 Codex 额度，不提供凭据或账号操作。Termius 继续用独立手机首页。

## 复核

`python3 -I qa/legacy.py` 检查 SGR、X10 触控和 UTF-8 拆包。Go 测试覆盖权限、设备范围、暂停和页面资源。xterm.js 6.0.0 已打包，许可随源码提供。

仅做本机开发联调时，可用 `/bin/zsh phone/build.zsh --with-qa`，再运行 `/bin/zsh qa/web-lab.zsh`。测试版只在 127.0.0.1 的 19436 端口提供模拟会话。联调预览时另在测试目录运行 python3 -I qa/example.py，模拟网页只绑定于 127.0.0.1 的 19437 端口，测试版仅接受该测试服务。它启动隔离的 Herdr 和只回显字符的测试进程。可在新终端用 `touch "$(cat preview/web-test-lab)/finish"` 结束测试。生产程序不包含该监听入口。浏览器联调脚本 slow.js、drop.js 使用 Playwright CLI 的 run-code 功能，flow.cjs 需要 Node.js 的 ws 包。


## 预览和历史

独立预览在手机端通过按钮发起，关闭预览、更换站点或断连接时结束。浏览器凭据不会作为参数传给目标站点。默认只接受 GET、HEAD，交互模式还允许同源写入和 WebSocket。只在经确认的项目上打开交互权限。不跟随站外重定向，不跳过 HTTPS 证书验证。若前端跨端口访问后端，可在开发服务器配置同源 API 代理。

普通历史通过独立线程读取所选终端的 ANSI 快照，去掉控制序列和可见区域，再向手机发送增量。预读功能使用 Herdr 自带的空闲助手文本读取方式，可能在 Mac 上出现短暂滚屏。可在 iPhone 的菜单里关闭。开发测试可执行 /bin/zsh qa/alt-lab.zsh，验证模拟备用屏幕预读和视口恢复。
