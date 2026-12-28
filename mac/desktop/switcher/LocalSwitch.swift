import AppKit
import Foundation
import SwitcherCore
import Darwin

// There is no unattended mode. Every request gets a fresh native review dialog on this Mac.
@main
struct LocalSwitch {
    static let managerID="com.liuzhao.codex-account-switcher"
    static let managerURL=URL(fileURLWithPath:"/Applications/Codex Account Switcher.app")
    static let support=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Codex Account Switcher")
    static func reviewNames(_ request:Selection) throws -> (ProfileIndex.Row,ProfileIndex.Row) {
        let index=try JSONDecoder().decode(ProfileIndex.self,from:Data(contentsOf:support.appendingPathComponent("accounts.json")))
        return try index.validate(request)
    }
    @MainActor static func confirm(_ old:String,_ new:String,_ service:AccountProvider) -> Bool {
        let app=NSApplication.shared
        app.setActivationPolicy(.accessory)
        let alert=NSAlert()
        alert.alertStyle = .warning
        let isAgy=service == .antigravity
        if isAgy {
            alert.messageText="切换 Antigravity CLI 账号？"
            alert.informativeText="当前  "+old+"\n目标  "+new+"\n\n将通过 Codex Account Switcher 的切换组件更新 agy 登录，可能出现 macOS 钥匙串确认。账号管理器将重新打开。\n\nCodex 登录和桌面端保持不变。当前 agy 会话请在任务结束后重开。"
        } else {
        alert.messageText="切换这台 Mac 的 Codex 账号？"
        alert.informativeText="当前  "+old+"\n目标  "+new+"\n\n将暂时退出并重新打开正在运行的 Codex 桌面端及账号管理器。这可能中断桌面任务，请先保存工作。\n\n此操作影响默认登录。已有 CLI 请在任务结束后重新启动。Antigravity 登录保持不变。"
        }
        alert.addButton(withTitle:"取消")
        alert.addButton(withTitle:isAgy ? "切换 agy 账号" : "切换账号并重新打开")
        alert.buttons[0].keyEquivalent="\r"
        alert.buttons[1].keyEquivalent=""
        app.activate(ignoringOtherApps:true)
        return alert.runModal() == .alertSecondButtonReturn
    }
    @MainActor static func run(_ request:Selection) async -> Int32 {
        guard Bundle(url:managerURL)?.bundleIdentifier==managerID else {return 20}
        let names:(ProfileIndex.Row,ProfileIndex.Row)
        do {names=try reviewNames(request)} catch {return 21}
        guard confirm(names.0.localCaption,names.1.localCaption,request.service) else {return 10}
        guard let reviewed=try? reviewNames(request),
              names.0.localCaption==reviewed.0.localCaption,
              names.1.localCaption==reviewed.1.localCaption else {return 21}
        let desktop=SessionDesktop()
        let managers=NSRunningApplication.runningApplications(withBundleIdentifier:managerID)
        var result:Int32=0
        do {
            // Stop the cached registry writer first. No forced quit. Only the agy branch uses the vendor Keychain interface.
            for tool in managers where !tool.isTerminated {
                guard tool.terminate() else {throw Refused.busy}
            }
            let end=Date().addingTimeInterval(18)
            while managers.contains(where:{!$0.isTerminated}) && Date()<end {try await Task.sleep(for:.milliseconds(150))}
            guard NSRunningApplication.runningApplications(withBundleIdentifier:managerID).isEmpty else {throw Refused.busy}
            let keyring:(any AntigravityActiveCredentialStore)? = request.service == .antigravity ? SystemAntigravityActiveCredentialStore.resolved() : nil
            let store=AccountStore(baseURL:support,activeHomeURL:FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".codex"),antigravityStore:keyring)
            try await transfer(request, store:store, desktop:desktop)
        } catch Refused.changed {result=21}
          catch Refused.busy {result=22}
          catch let err as OperationError {
            switch err.stage {
            case .closeDesktop: result=22
            case .reopenDesktop: result=24
            case .verifyTargetIdentity,.commitActiveAccountID: result=25
            default:result=23
            }
        } catch {result=23}
        // Put the apps back after a refused switch or an upstream rollback.
        if result != 0 {try? await desktop.reopenDesktop()}
        if !managers.isEmpty && NSRunningApplication.runningApplications(withBundleIdentifier:managerID).isEmpty {
            let cfg=NSWorkspace.OpenConfiguration()
            cfg.activates=false
            do {_ = try await NSWorkspace.shared.openApplication(at:managerURL,configuration:cfg)}
            catch {if result==0 {result=26}}
        }
        return result
    }
    @MainActor static func main() async {
        guard CommandLine.arguments.count==1, isatty(STDIN_FILENO)==0,
              let q=try? JSONDecoder().decode(Selection.self,from:FileHandle.standardInput.readDataToEndOfFile()) else {exit(21)}
        let lockpath=URL(fileURLWithPath:CommandLine.arguments[0]).deletingLastPathComponent().appendingPathComponent("account.lock").path
        let fd=open(lockpath,O_CREAT|O_RDWR|O_NOFOLLOW,0o600)
        guard fd>=0,flock(fd,LOCK_EX|LOCK_NB)==0 else {exit(22)}
        let outcome=await run(q)
        close(fd)
        exit(outcome)
    }
}
private actor SessionDesktop:DesktopControlling {
    let driver=DesktopController()
    var wasOpen=false
    func closeDesktop() async throws {
        guard NSRunningApplication.runningApplications(withBundleIdentifier:LocalSwitch.managerID).isEmpty else {throw Refused.busy}
        wasOpen = !NSRunningApplication.runningApplications(withBundleIdentifier:"com.openai.codex").isEmpty
        try await driver.closeDesktop()
    }
    func reopenDesktop() async throws {
        if wasOpen {
            if NSRunningApplication.runningApplications(withBundleIdentifier:"com.openai.codex").isEmpty {try await driver.reopenDesktop()}
            wasOpen=false
        }
    }
}
