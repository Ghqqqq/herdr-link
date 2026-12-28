import Foundation
import Darwin

let launcherNames=["codex":"Codex","claude":"Claude Code","agy":"Antigravity"]
struct ShellStarting:Error {}
struct Failure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
    init(_ message: String) { self.message = message }
}
struct PanelItem: Identifiable, Equatable {
    let id: String
    let workspace, tab, title, detail, path, kind, state: String
    let current: Bool
    var status: String {
        switch state {
        case "stopped": return "已暂停"
        case "background": return "在后台"
        case "booting": return "启动中"
        case "home": return "工作台"
        case "working": return "运行中"
        case "blocked": return "待确认"
        case "done": return "已完成"
        case "idle": return "空闲"
        default: return kind.isEmpty ? "终端" : "未识别"
        }
    }
    var order: Int { ["blocked":0,"stopped":1,"done":2,"working":3,"idle":4,"home":6][state] ?? 5 }
}
struct Snapshot: Equatable {
    var items: [PanelItem] = []
    var spaces = 0
    var zoomed = false
    var reference:String?=nil
    var context: PanelItem? { items.first(where:{$0.id==reference}) ?? focused }
    var focused: PanelItem? { items.first(where: { $0.current }) }
}
typealias Dict = [String:Any]
struct Herdr {
    let path: String
    func request(_ method:String, _ params:Dict = [:]) throws -> Dict {
        let missing = Failure("无法连接 Herdr。请在 Ghostty 中运行 herdr 后重试。")
        var addr=sockaddr_un()
        let bytes=Array(path.utf8CString)
        guard path.hasPrefix("/"), bytes.count <= MemoryLayout.size(ofValue:addr.sun_path) else { throw missing }
        addr.sun_family=sa_family_t(AF_UNIX)
        addr.sun_len=UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of:&addr.sun_path) { buffer in buffer.copyBytes(from:bytes.map{UInt8(bitPattern:$0)}) }
        let fd=socket(AF_UNIX,SOCK_STREAM,0)
        guard fd>=0 else { throw missing }
        defer { Darwin.close(fd) }
        var timeout=timeval(tv_sec:method=="agent.start" ? 12:3,tv_usec:0)
        var yes:Int32=1
        setsockopt(fd,SOL_SOCKET,SO_NOSIGPIPE,&yes,socklen_t(MemoryLayout<Int32>.size))
        for opt in [SO_RCVTIMEO,SO_SNDTIMEO] {
            setsockopt(fd,SOL_SOCKET,opt,&timeout,socklen_t(MemoryLayout<timeval>.size))
        }
        let result=withUnsafePointer(to:&addr) { ptr in
            ptr.withMemoryRebound(to:sockaddr.self,capacity:1) {
                Darwin.connect(fd,$0,socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard result==0 else {throw missing}
        var outgoing=try JSONSerialization.data(withJSONObject:["id":UUID().uuidString,"method":method,"params":params])
        outgoing.append(10)
        try outgoing.withUnsafeBytes { (ptr:UnsafeRawBufferPointer) in
            var sent=0
            while sent<ptr.count {
                let n=Darwin.write(fd,ptr.baseAddress!.advanced(by:sent),ptr.count-sent)
                if n<=0 { throw missing }; sent+=n
            }
        }
        var data=Data(), buffer=[UInt8](repeating:0,count:16384)
        while data.count<8_388_608 {
            let n=Darwin.read(fd,&buffer,buffer.count)
            guard n>0 else { throw missing }
            if let end=buffer[..<n].firstIndex(of:10) { data.append(contentsOf:buffer[..<end]);break }
            data.append(contentsOf:buffer[..<n])
        }
        guard let object=try JSONSerialization.jsonObject(with:data) as? Dict else { throw missing }
        if let err=object["error"] as? Dict {
            let code=err["code"] as? String ?? "unknown"
            if method=="agent.start" && code=="agent_pane_busy" {throw ShellStarting()}
            if method=="agent.start" { throw Failure("新标签页已打开，请查看终端中的启动提示（"+code+"）。") }
            throw Failure("Herdr 暂时无法执行此操作（"+code+"）。")
        }
        guard let answer=object["result"] as? Dict else { throw missing }
        return answer
    }
    func snapshot() throws -> Snapshot {
        let response=try request("session.snapshot")
        guard let raw=response["snapshot"] as? Dict, let panes=raw["panes"] as? [Dict],
              let spaces=raw["workspaces"] as? [Dict], let tabs=raw["tabs"] as? [Dict] else { throw Failure("无法读取 Herdr 工作区。") }
        let f=raw["focused_pane_id"] as? String
        let z=(raw["layouts"] as? [Dict])?.first(where: { ($0["focused_pane_id"] as? String)==f })?["zoomed"] as? Bool ?? false
        var items:[PanelItem]=[]
        var reference:String?
        for pane in panes {
            guard let id=pane["pane_id"] as? String,let wid=pane["workspace_id"] as? String,let tid=pane["tab_id"] as? String else { continue }
            let space=spaces.first{($0["workspace_id"] as? String)==wid}?["label"] as? String ?? wid
            let tab=tabs.first{($0["tab_id"] as? String)==tid}?["label"] as? String ?? tid
            let tokens=pane["tokens"] as? Dict ?? [:]
            if tokens["hd_live"] as? String=="1", let own=pane["terminal_id"] as? String,
               !own.isEmpty, tokens["hd_live_own"] as? String==own {
                if id==f, let owner=tokens["hd_live_for"] as? String, let terminal=tokens["hd_live_tid"] as? String,
                   !terminal.isEmpty, panes.contains(where: {
                       $0["pane_id"] as? String==owner && $0["terminal_id"] as? String==terminal
                   }) { reference=owner }
                continue
            }
            let isHome=tokens["hd_home"] as? String=="1" || (pane["label"] as? String=="Herdr · 首页" && pane["agent"] as? String == nil)
            if isHome && f==id {reference=tokens["hd_ref"] as? String}
            let rawAgent=(pane["agent"] as? String ?? "").lowercased()
            let agent=isHome ? "home":(["agy","antigravity-cli","antigravity_cli","antigravity"].contains(rawAgent) ? "agy" : rawAgent)
            let path=pane["foreground_cwd"] as? String ?? pane["cwd"] as? String ?? ""
            let label=pane["label"] as? String ?? ""
            let appName=launcherNames[agent.lowercased()] ?? (pane["display_agent"] as? String ?? agent)
            let state=isHome ? "home":(tokens["hd_state"] as? String ?? pane["agent_status"] as? String ?? "unknown")
            let tabName=Int(tab) != nil ? "标签 "+tab : tab
            let title = isHome ? "Herdr 首页":(!label.isEmpty ? label : (!appName.isEmpty ? appName : (Int(tab) == nil ? tab : "终端")))
            let project = space=="~" ? "主目录" : space
            let detail=project+"  /  "+tabName+"  ·  "+(id.split(separator:":").last.map(String.init) ?? id)
            items.append(PanelItem(id:id,workspace:wid,tab:tid,title:title,detail:detail,path:path,kind:agent.lowercased(),state:state,current:id==f))
        }
        return Snapshot(items:items.sorted{$0.order<$1.order},spaces:spaces.count,zoomed:z,reference:reference)
    }
    func openDesk(_ page:String) throws {
        guard ["remote","accounts"].contains(page) else {throw Failure("页面不存在")}
        let task=Process()
        task.executableURL=URL(fileURLWithPath:"/opt/homebrew/bin/python3")
        task.arguments=["-I",NSHomeDirectory()+"/.config/herdr/desk/desk.py",page]
        task.environment=["HOME":NSHomeDirectory(),"PATH":"/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin","HERDR_SOCKET_PATH":path]
        task.standardOutput=FileHandle.nullDevice;task.standardError=FileHandle.nullDevice
        try task.run();task.waitUntilExit()
        if task.terminationStatus != 0 {throw Failure("请先在 Ghostty 中打开 Herdr 首页")}
    }
    func newTab(_ item:PanelItem, _ kind:String) throws {
        var params:Dict=["workspace_id":item.workspace,"focus":true]
        if item.path.hasPrefix("/") { params["cwd"]=item.path }
        if !kind.isEmpty {
            guard let name=launcherNames[kind] else {throw Failure("助手名称无效")}
            params["label"]=name
        }
        let response=try request("tab.create",params)
        if kind.isEmpty {return}
        guard let newPane=response["root_pane"] as? Dict,let id=newPane["pane_id"] as? String else {throw Failure("未找到新标签页，请在终端中启动助手。")}
        // Only target the brand new shell. Herdr checks readiness and never sends a prompt here.
        Thread.sleep(forTimeInterval:0.35)
        let name=kind+"-"+UUID().uuidString.prefix(6).lowercased()
        for _ in 0..<10 {
            do {
                _=try request("agent.start",["kind":kind,"name":name,"pane_id":id,"timeout_ms":6500])
                return
            } catch is ShellStarting {
                Thread.sleep(forTimeInterval:0.25)
            }
        }
        throw Failure("终端尚未就绪，已保留新标签页。")
    }
}
