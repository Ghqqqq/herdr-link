import SwiftUI
import AppKit

let blue=Color(red:0.61,green:0.76,blue:1.0)
let mint=Color(red:0.51,green:0.9,blue:0.79)
let peach=Color(red:1,green:0.69,blue:0.54)
let iris=Color(red:0.80,green:0.71,blue:1.0)
let muted=Color(red:0.66,green:0.69,blue:0.79)
let ink=Color(red:0.92,green:0.93,blue:0.99)
let rule=Color.white.opacity(0.095)
let backdrop=Color(red:0.102,green:0.105,blue:0.158)
let symbols=["home":"mountain.2.fill","agy":"sparkles","codex":"chevron.left.forwardslash.chevron.right","claude":"sun.max.fill","":"terminal"]
let tones=["home":blue,"agy":iris,"codex":mint,"claude":peach,"":blue]
let app=NSApplication.shared
func finish() {
    app.hide(nil)
    app.terminate(nil)
}

final class Model:ObservableObject {
    let api:Herdr
    @Published var data=Snapshot()
    @Published var error=""
    @Published var busy=""
    @Published var search=""
    @Published var selected=""
    @Published var editing=false
    @Published var draft=""
    var renameID=""
    var modal=false
    var fetching=false
    var timer:Timer?
    init(_ api:Herdr) { self.api=api }
    var matches:[PanelItem] { data.items.filter{search.isEmpty || ($0.title+" "+$0.detail+" "+$0.path+" "+$0.kind+" "+$0.status).localizedCaseInsensitiveContains(search)} }
    func start() {
        refresh()
        timer=Timer.scheduledTimer(withTimeInterval:1.2,repeats:true){[weak self] _ in self?.refresh()}
    }
    func refresh() {
        guard !fetching,busy.isEmpty,!modal else{return}
        fetching=true
        DispatchQueue.global(qos:.userInitiated).async { [self] in
            let result=Result{try api.snapshot()}
            DispatchQueue.main.async { [self] in
                fetching=false
                switch result {
                case .success(let next):
                    if data != next { data=next }
                    if error.hasPrefix("无法连接") {error=""}
                    if !matches.contains(where:{$0.id==selected}) {selected=matches.first(where:{$0.current})?.id ?? matches.first?.id ?? ""}
                case .failure(let e): error=e.localizedDescription
                }
            }
        }
    }
    func act(_ name:String, close:Bool=true, _ operation:@escaping (Herdr)throws->Void) {
        guard busy.isEmpty else {return}
        error="";busy=name
        DispatchQueue.global(qos:.userInitiated).async { [self] in
            let outcome=Result {try operation(api)}
            DispatchQueue.main.async { [self] in
                busy=""
                switch outcome {
                case .success:
                    if close {finish()} else {editing=false;refresh()}
                case .failure(let e):error=e.localizedDescription;refresh()
                }
            }
        }
    }
    func desk(_ name:String) {
        act("正在打开首页"){try $0.openDesk(name)}
    }
    func tab(_ kind:String) {
        guard let item=data.context else {return}
        act(kind.isEmpty ? "正在新建标签页" : "正在启动 "+(launcherNames[kind] ?? kind)){try $0.newTab(item,kind)}
    }
    func split(_ direction:String) {
        guard let item=data.focused else{return}
        act("正在分屏"){_ = try $0.request("pane.split",["target_pane_id":item.id,"direction":direction,"focus":true])}
    }
    func zoom() {
        guard let item=data.focused else{return}
        act("正在切换布局"){_ = try $0.request("pane.zoom",["pane_id":item.id,"mode":"toggle"])}
    }
    func focus(_ item:PanelItem) {
        act("正在切换"){_ = try $0.request("pane.focus",["pane_id":item.id])}
    }
    func rename(_ item:PanelItem) {
        guard item.kind != "home" else {error="首页名称用于恢复工作台，请选择普通窗格。";return}
        renameID=item.id;draft=item.title;editing=true
    }
    func save() {
        let text=String(draft.trimmingCharacters(in:.whitespacesAndNewlines).prefix(48))
        guard !text.isEmpty else{return}
        let id=renameID
        act("正在保存",close:false){_ = try $0.request("pane.rename",["pane_id":id,"label":text])}
    }
    func project() {
        let chooser=NSOpenPanel()
        chooser.canChooseDirectories=true;chooser.canChooseFiles=false;chooser.allowsMultipleSelection=false
        chooser.prompt="新建工作区";chooser.message="选择项目文件夹"
        if let path=data.context?.path,path.hasPrefix("/"){chooser.directoryURL=URL(fileURLWithPath:path)}
        modal=true
        let result=chooser.runModal()
        modal=false
        app.activate(ignoringOtherApps:true)
        guard result == .OK,let folder=chooser.url else{return}
        act("正在打开项目"){_ = try $0.request("workspace.create",["cwd":folder.path,"label":folder.lastPathComponent,"focus":true])}
    }
    func step(_ step:Int) {
        let rows=matches
        guard !rows.isEmpty else {return}
        let idx=rows.firstIndex(where:{$0.id==selected}) ?? 0
        selected=rows[(idx+step+rows.count)%rows.count].id
    }
}

struct Hover:ButtonStyle {
    var tint:Color=ink
    var style:Bool=false
    func makeBody(configuration:Configuration) -> some View { Face(config:configuration,tint:tint,style:style) }
    struct Face:View {
        let config:ButtonStyle.Configuration
        let tint:Color
        let style:Bool
        @State var over=false
        func fill()->Double { config.isPressed ? 0.23 : over ? (style ? 0.17 : 0.1) : (style ? 0.077 : 0.0) }
        var body:some View {
            config.label.contentShape(Rectangle()).background(tint.opacity(fill()), in:RoundedRectangle(cornerRadius:style ? 12:8))
                .overlay(RoundedRectangle(cornerRadius:style ? 12:8).stroke(tint.opacity(style ? (over ? 0.54:0.16) : 0),lineWidth:1))
                .onHover{over=$0}.animation(.easeOut(duration:0.11),value:over)
        }
    }
}
struct Key:View {
    let text:String
    init(_ text:String) {self.text=text}
    var body:some View {
        Text(text).font(.system(size:11,weight:.medium,design:.rounded)).foregroundColor(muted)
            .padding(.horizontal,5).frame(minWidth:19,minHeight:18).background(Color.white.opacity(0.055),in:RoundedRectangle(cornerRadius:5))
            .overlay(RoundedRectangle(cornerRadius:5).stroke(rule))
    }
}
struct Launch:View {
    let kind:String
    let label:String
    let key:String
    let callback:()->Void
    var body:some View {
        let tint=tones[kind] ?? blue
        Button(action:callback){
            HStack(spacing:7) {
                Image(systemName:symbols[kind] ?? "terminal").font(.system(size:19,weight:.medium)).foregroundColor(tint).frame(width:26)
                Text(label).font(.system(size:14,weight:.semibold)).lineLimit(1).minimumScaleFactor(0.9).foregroundColor(ink)
                Spacer(minLength:0)
                Key(key)
            }.padding(.horizontal,11).frame(maxWidth:.infinity,minHeight:60)
        }.buttonStyle(Hover(tint:tint,style:true))
    }
}
struct LineAction:View {
    let icon:String
    let text:String
    let key:String
    let action:()->Void
    var body:some View {
        Button(action:action){
            HStack(spacing:7){
                Image(systemName:icon).font(.system(size:14,weight:.medium)).foregroundColor(blue)
                Text(text).font(.system(size:13,weight:.medium)).foregroundStyle(ink)
                Key(key)
            }.frame(maxWidth:.infinity,minHeight:36)
        }.buttonStyle(Hover())
    }
}
struct ItemRow:View {
    @ObservedObject var model:Model
    var item:PanelItem
    @State private var over=false
    var body:some View {
        let selected=model.selected==item.id
        let statusColor = ["blocked":peach,"stopped":peach,"working":blue,"done":mint,"home":blue][item.state] ?? muted
        HStack(spacing:8) {
            Button{model.focus(item)} label:{
                HStack(spacing:11){
                    Image(systemName:symbols[item.kind] ?? "sparkles").foregroundStyle(tones[item.kind] ?? blue)
                        .font(.system(size:15,weight:.semibold)).frame(width:32,height:32).background(Color.white.opacity(0.06),in:RoundedRectangle(cornerRadius:9))
                    VStack(alignment:.leading,spacing:3){
                        HStack(spacing:7){
                            Text(item.title).font(.system(size:14,weight:.semibold)).foregroundColor(ink).lineLimit(1).truncationMode(.middle)
                            if item.current {Text("当前").foregroundStyle(blue).font(.system(size:10,weight:.medium)).padding(.horizontal,5).padding(.vertical,1).background(blue.opacity(0.12),in:RoundedRectangle(cornerRadius:4))}
                        }
                        Text(item.detail).font(.system(size:12)).foregroundStyle(muted).lineLimit(1).truncationMode(.middle)
                    }
                    Spacer()
                    HStack(spacing:6){
                        if item.kind != "" {Circle().fill(statusColor).frame(width:6,height:6)}
                        Text(item.status).font(.system(size:12)).foregroundStyle(statusColor)
                    }
                }.padding(.leading,12).frame(height:56).contentShape(Rectangle())
            }.buttonStyle(.plain).help("切换到该窗格 · "+item.path)
            if item.kind != "home" { Button{model.rename(item)} label:{Image(systemName:"pencil").font(.system(size:13)).foregroundStyle(muted).frame(width:28,height:28)}
                .buttonStyle(Hover()).help("重命名窗格").padding(.trailing,9) } else { Spacer().frame(width:16) }
        }.background(selected ? blue.opacity(0.115) : over ? Color.white.opacity(0.05) : .clear,in:RoundedRectangle(cornerRadius:10))
            .onHover{over=$0}
    }
}
struct Controls:View {
    @ObservedObject var m:Model
    @FocusState private var textActive:Bool
    @State private var searching=false
    @State private var monitor:Any?
    var root:String {
        guard let path=m.data.context?.path,!path.isEmpty else{return "本地工作区"}
        return (path as NSString).abbreviatingWithTildeInPath=="~" ? "主目录  ~" : (path as NSString).abbreviatingWithTildeInPath
    }
    func search() {searching=true;DispatchQueue.main.async{textActive=true}}
    func handle(_ e:NSEvent)->NSEvent? {
        if m.modal || !NSApp.isActive || NSApp.keyWindow?.title != "Herdr 控制面板" {return e}
        if e.keyCode==53 {
            if m.editing {m.editing=false}
            else if searching {searching=false;m.search=""}
            else { finish() }
            return nil
        }
        if !m.busy.isEmpty {return nil}
        if m.editing || searching {
            if e.modifierFlags.contains(.command),let ch=e.charactersIgnoringModifiers,let a=["a":"selectAll:","v":"paste:","c":"copy:","x":"cut:","z":"undo:"][ch] {
                NSApp.sendAction(NSSelectorFromString(a),to:nil,from:nil);return nil
            }
            if m.editing {return e}
        }
        switch e.keyCode {
        case 125:m.step(1);return nil
        case 126:m.step(-1);return nil
        case 36,76:if let item=m.matches.first(where:{$0.id==m.selected}) {m.focus(item)};return nil
        default:break
        }
        if searching || !e.modifierFlags.intersection([.control,.option,.command,.shift]).isEmpty {return e}
        switch e.keyCode {
        case 8:m.tab("codex")
        case 0:m.tab("claude")
        case 5:m.tab("agy")
        case 46:m.desk("remote")
        case 32:m.desk("accounts")
        case 17:m.tab("")
        case 31:m.project()
        case 9:m.split("right")
        case 4:m.split("down")
        case 6:m.zoom()
        case 3:search()
        case 15:if let item=m.data.focused {m.rename(item)}
        default:return e
        }
        return nil
    }
    var header:some View {
        HStack(spacing:12) {
            Image(systemName:"mountain.2.fill").font(.system(size:23,weight:.medium)).foregroundStyle(blue)
            VStack(alignment:.leading,spacing:2) {
                Text("Herdr").foregroundStyle(ink).font(.system(size:20,weight:.bold,design:.rounded))
                Text(root).lineLimit(1).truncationMode(.middle).foregroundStyle(muted).font(.system(size:12))
            }
            Spacer()
            Button{m.desk("accounts")}label:{HStack(spacing:7){Image(systemName:"person.2");Text("账号");Key("U")}.font(.system(size:13,weight:.medium)).foregroundStyle(mint).padding(.horizontal,9).frame(height:34)}.buttonStyle(Hover())
            Button{m.desk("remote")}label:{HStack(spacing:7){Image(systemName:"network");Text("远控");Key("M")}.font(.system(size:13,weight:.medium)).foregroundStyle(iris).padding(.horizontal,9).frame(height:34)}.buttonStyle(Hover())
            Button{m.project()}label:{HStack(spacing:7){Image(systemName:"folder.badge.plus");Text("打开项目");Key("O")}.font(.system(size:13,weight:.medium)).foregroundStyle(ink).padding(.horizontal,10).frame(height:34)}
                .buttonStyle(Hover()).help("选择文件夹并在新工作区打开")
            Button{finish()}label:{Image(systemName:"xmark").font(.system(size:12,weight:.semibold)).foregroundStyle(muted).frame(width:28,height:28)}
                .buttonStyle(Hover()).help("关闭面板（Esc）")
        }
    }
    var body:some View {
        VStack(spacing:0) {
            VStack(alignment:.leading,spacing:0){
                header.padding(.bottom,23)
                Text("在当前目录新建标签页").foregroundStyle(muted).font(.system(size:12,weight:.medium)).padding(.bottom,10)
                HStack(spacing:10) {
                    Launch(kind:"codex",label:"Codex",key:"C"){m.tab("codex")}
                    Launch(kind:"claude",label:"Claude Code",key:"A"){m.tab("claude")}
                    Launch(kind:"agy",label:"Antigravity",key:"G"){m.tab("agy")}
                    Launch(kind:"",label:"终端",key:"T"){m.tab("")}
                }.disabled(m.data.context==nil)
                HStack(spacing:0){
                    LineAction(icon:"rectangle.split.2x1",text:"左右分屏",key:"V"){m.split("right")}
                    LineAction(icon:"rectangle.split.1x2",text:"上下分屏",key:"H"){m.split("down")}
                    LineAction(icon:m.data.zoomed ? "arrow.down.right.and.arrow.up.left":"arrow.up.left.and.arrow.down.right",text:m.data.zoomed ? "还原窗格":"放大窗格",key:"Z"){m.zoom()}
                    LineAction(icon:"pencil",text:"重命名",key:"R"){if let item=m.data.focused {m.rename(item)}}
                }.disabled(m.data.focused==nil).padding(.vertical,12)
                Rectangle().fill(rule).frame(height:1)
                HStack(spacing:8) {
                    if m.editing {
                        Text("窗格名称").font(.system(size:13)).foregroundStyle(muted)
                        TextField("输入名称",text:$m.draft).textFieldStyle(.roundedBorder).focused($textActive).onSubmit{m.save()}
                        Button("取消"){m.editing=false}
                        Button("保存"){m.save()}.buttonStyle(.borderedProminent).tint(blue).foregroundStyle(.black)
                    } else if searching {
                        Image(systemName:"magnifyingglass").foregroundStyle(muted)
                        TextField("搜索项目、窗格或状态",text:$m.search).textFieldStyle(.plain).focused($textActive).onChange(of:m.search){_,_ in m.selected=m.matches.first?.id ?? ""}
                        Button("取消"){searching=false;m.search=""}.buttonStyle(.plain).foregroundStyle(blue)
                    } else {
                        Text("切换窗格").font(.system(size:14,weight:.semibold)).foregroundStyle(ink)
                        Text(String(m.data.items.count)).font(.system(size:12,weight:.medium)).foregroundStyle(muted)
                        Spacer()
                        Button{search()} label:{HStack(spacing:6){Image(systemName:"magnifyingglass");Text("搜索");Key("F")}.font(.system(size:12)).padding(.horizontal,6).frame(height:28).foregroundStyle(muted)}
                            .buttonStyle(Hover())
                    }
                }.frame(height:49)
                ScrollViewReader{proxy in
                    ScrollView{
                        LazyVStack(spacing:4){
                            if m.matches.isEmpty {
                                Text(searching ? "没有匹配的窗格" : "暂无窗格").foregroundStyle(muted).frame(height:56)
                            }
                            ForEach(m.matches){ item in ItemRow(model:m,item:item).id(item.id) }
                        }
                    }.scrollIndicators(.automatic).frame(height:CGFloat(max(1,min(m.data.items.count,4)))*60)
                        .onChange(of:m.selected){_,id in proxy.scrollTo(id,anchor:.center)}
                }
            }.padding(.horizontal,22).padding(.top,21).padding(.bottom,13).disabled(!m.busy.isEmpty)
            Rectangle().fill(rule).frame(height:1)
            HStack(spacing:7){
                if !m.busy.isEmpty {
                    ProgressView().controlSize(.small)
                    Text(m.busy); Spacer()
                } else if !m.error.isEmpty {
                    Image(systemName:"exclamationmark.circle").foregroundStyle(peach)
                    Text(m.error).lineLimit(2).foregroundStyle(peach)
                    Spacer()
                    Button("确定"){m.error=""}.buttonStyle(.plain)
                } else {
                    Circle().fill(m.data.spaces>0 ? mint : muted).frame(width:6,height:6)
                    Text("本机 · "+String(m.data.spaces)+" 个工作区")
                    Spacer()
                    Key("↑↓");Text("选择").padding(.trailing,6)
                    Key("↩");Text("切换").padding(.trailing,6)
                    Key("esc");Text("关闭")
                }
            }.foregroundStyle(muted).font(.system(size:12)).frame(height:43).padding(.horizontal,23).background(Color.black.opacity(0.115))
        }.frame(width:796).fixedSize(horizontal:false,vertical:true)
            .background(LinearGradient(colors:[Color(red:0.132,green:0.143,blue:0.212),backdrop],startPoint:.topLeading,endPoint:.bottomTrailing))
            .clipShape(RoundedRectangle(cornerRadius:21,style:.continuous))
            .overlay(RoundedRectangle(cornerRadius:21,style:.continuous).strokeBorder(Color.white.opacity(0.15),lineWidth:1))
            .preferredColorScheme(.dark)
            .onChange(of:m.editing){_,editing in if editing {DispatchQueue.main.async{textActive=true}}}
            .onAppear{monitor=NSEvent.addLocalMonitorForEvents(matching:.keyDown,handler:handle)}
            .onDisappear{if let monitor {NSEvent.removeMonitor(monitor)}}
    }
}
