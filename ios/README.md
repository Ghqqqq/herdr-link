# Herdr Link · iPhone

原生 iPhone 与 iPad 客户端，用 SwiftUI 和 UIKit 编写。离线演示无需 Mac 或 Tailscale，也不会运行命令。

## 2.0

首屏是收件箱，助手会话显示成对话，终端和网页只在需要时打开。界面的分工和规则见 `docs/ui-map.md`，连接协议见 `docs/protocol-v2.md`。

### 会话

- 新任务可以选助手怎么启动。“完全放行”是默认：不再询问权限，也信任这个文件夹，Codex 还会关掉沙盒。“每次询问”按 Mac 上的设置来，需要时把问题送到手机。选择记在这台手机上，三种助手共用。
- 长按或左滑会话，或者在会话的菜单里，可以关闭会话。关闭前会说明有没有工作会被打断。对话记录留在 Mac 上。没发出去的文字留在收件箱里。
- worker 名单里可以“清空已完成”，长按一个可以单独移除。这只影响这台手机上的名单，对话里的消息和 worker 的页面都还在。重新开始工作的 worker 会自己回来。

### 终端

- 终端画面由 App 自己绘制（`Source/UI2/Terminal`），不再使用网页组件。同一台手机上看过的终端再次打开时，先显示变暗的上一次画面，实时画面到了再变亮。画面只在内存里，忘记 Mac 时一起清除。
- 上下滑动看以前的输出，滑动在本机完成。全屏程序没有以前的输出，滑动会变成 Mac 上的滚轮。
- 键盘弹出时，Mac 上的终端大小不变，画面自动移到光标所在的位置。
- 双指捏合调字号。没有调过时，字号跟随系统文字大小。
- 长按选择文字，可以拷贝、全选、粘贴，或者引用到对话。
- 点链接：网页在 App 里打开，Mac 上的网页文件也可以，要写完整路径，例如 `~/site/index.html`。
- 点摇杆展开方向键和粘贴，点 Ctrl 再选一个字母。按住摇杆拖动可以连续移动。
- 在普通终端里打字时，未送达的字先用较淡的颜色显示。每一行要等第一个字真的出现在屏幕上才开始，密码因此不会显示。
- 普通终端第一次按回车，会先把要执行的那一行放在按键上方，再按一次才执行。其间按了别的键就要重新看一遍，并且要等新的画面。很长的一行如果拼不完整，会写“看不全”，这时请在 Mac 上执行。粘贴多行时总是先看全部内容，然后一行一行执行，每一行都等 Mac 回答，有一行没送到就停下，剩下的还在。不确定有没有送到时，剩下的只供拷贝。

### 网页

- 对话、请求卡片、worker 报告和终端里的链接，点一下就在 App 里打开。没有单独的入口。展开的 Duo 和 iPad 上，网页和对话并排。邮件等其他链接交给系统。
- Mac 上的网页用它自己的地址 `http://localhost:端口` 打开，表单、登录、热更新和对其他端口的请求都和在 Mac 上一样。只在网页打开、App 在前台时，手机才占用这些端口（1024 至 65535）。自签证书只对本机地址有效。
- 网页文件也能打开：html、htm、xhtml、svg、pdf 和图片。写成链接，或者单独写成行内代码的路径都可以点，相对路径从会话的文件夹算起。
- 从上往下拉、从左边缘右滑，或者点关闭，就回到原来读到的位置。再点同一个链接，网页还在原处。会话在这期间有新内容时，网页会重新载入。
- 点地址可以直接修改。“网页选项”里有拷贝、分享、用 Safari 打开和按电脑宽度显示。键盘快捷键：Command 加 R、[、]、L、W。
- 登录状态和网页保存的数据留在手机上，忘记 Mac 时全部清除。
- 还不能下载文件。网页里写死的局域网地址（例如 `http://192.168.1.5:3000/api`）从手机直接访问，不经过 Mac。

只连接本人信任的设备。能操作终端，就能在 Mac 上执行命令。手机丢失或停用时，在 Mac 的 Herdr Link 撤销授权。

## 在 Xcode 打开

打开 `HerdrLink.xcodeproj`，选择 `HerdrLink` scheme。最低支持 iOS 17。工程附带本地依赖，正常构建不需要 XcodeGen，也不用安装 Node.js。

- 模拟器可直接运行，推荐先点「体验离线演示」。模拟器并不等价于已授权的真机，真实连接需使用已授权 iPhone。
- 装入真机需要开发者在 Xcode 的 Signing & Capabilities 选择自己的开发团队，必要时改为自己的唯一 Bundle Identifier，并按 iOS 提示完成设备信任与开发者模式设置。工程不带个人证书、团队或签名资料。未签名的设备构建产物无法直接安装。
- 仅在确实需要重新生成工程时，才在此目录运行 `xcodegen generate`。使用的工程定义是 `project.yml`。

## 本地验证

在项目根目录运行，需先安装对应的 Xcode iOS 平台及模拟器运行时。

```sh
/bin/zsh QA/typecheck.zsh
/bin/zsh QA/build.zsh sim
/bin/zsh QA/test.zsh "$SIMULATOR_UDID" unit
/bin/zsh QA/test.zsh "$SIMULATOR_UDID" ui
```

测试使用内存中的演示数据，需要专用的、已启动的模拟器。名字以 `testReal` 开头的测试连接真实的桥接程序，需要先运行 `mac/qa/simhost.zsh`，变量写在 `UITests/TermUITests.swift` 开头。`Tests/Frames` 是从隔离的 Herdr 录下的真实画面，用来证明终端逐行显示正确。构建日志和截图都写入不随项目交付的 `_build`。

## 连接和数据

正式版仅接受标准十进制 IPv4 字面量，范围为 `100.64.0.0/10`。控制连接固定为该地址 80 端口上的 `/v2/live`。WebSocket 由 Tailscale 隧道提供传输加密，客户端自身使用 ws，没有另加 TLS。客户端拒绝 HTTP 重定向，禁用代理、URL 缓存、Cookie 与凭据存储。应用传输安全（ATS）的正式配置只为 Tailscale 的 IPv4 地址段声明例外，另外允许网页里的 http 内容。Debug 模拟器额外允许回环地址，用于本机集成测试。

Mac 地址、草稿和最近的内容保存在 App 自己的目录里，使用系统文件保护，不进入备份。字号保存在系统偏好里。没有内置分析或第三方网络脚本。网页使用 WebKit 的持久数据存储。终端里的图标字体来自 Maple Mono NF CN 的子集，许可见 `Resources/Icons-LICENSE.txt`。

## 模拟器构建产物

`QA/release-sim.zsh` 生成只供 iOS 模拟器使用的 Release 应用并在本地临时签名，安装不会把该应用部署到实体 iPhone。已有专用模拟器时，可使用其设备标识进行复测。

```sh
/bin/zsh QA/release-sim.zsh
xcrun simctl install "$SIMULATOR_UDID" "$PWD/_build/Data/Build/Products/Release-iphonesimulator/HerdrLink.app"
xcrun simctl launch "$SIMULATOR_UDID" local.herdr.handheld
```
