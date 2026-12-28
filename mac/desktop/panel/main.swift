import SwiftUI
import AppKit
import Combine

class FloatingPanel:NSPanel {
    override var canBecomeKey:Bool {true}
    override var canBecomeMain:Bool {true}
}
final class Controller:NSObject, NSApplicationDelegate, NSWindowDelegate {
    var window:FloatingPanel!
    var model:Model!
    var sizeUpdate:AnyCancellable?
    var host:NSHostingView<Controls>!
    func applicationDidFinishLaunching(_ notification:Notification) {
        let raw=CommandLine.arguments.dropFirst().first ?? ""
        let path=raw.hasPrefix("/") ? raw:NSHomeDirectory()+"/.config/herdr/herdr.sock"
        let api=Herdr(path:path)
        model=Model(api)
        #if QA
        if CommandLine.arguments.contains("--sample") {
            model.data=Snapshot(items:[
                PanelItem(id:"w2:p1",workspace:"w2",tab:"w2:t1",title:"Claude Code",detail:"文稿校对  /  参考文献  ·  p1",path:"~/Documents/research",kind:"claude",state:"blocked",current:false),
                PanelItem(id:"w1:p1",workspace:"w1",tab:"w1:t1",title:"Codex",detail:"模型实验  /  数据处理  ·  p1",path:NSHomeDirectory()+"/Documents/Research",kind:"codex",state:"working",current:true),
                PanelItem(id:"w1:p3",workspace:"w1",tab:"w1:t3",title:"Antigravity",detail:"模型实验  /  绘制结果图  ·  p3",path:"~/Documents/Research",kind:"agy",state:"done",current:false),
                PanelItem(id:"w1:p2",workspace:"w1",tab:"w1:t2",title:"训练日志",detail:"模型实验  /  日志  ·  p2",path:"~/Documents/Research",kind:"",state:"unknown",current:false)
            ],spaces:2)
            model.selected="w1:p1"
        } else {model.start()}
        #else
        model.start()
        #endif
        let p=FloatingPanel(contentRect:NSRect(x:0,y:0,width:796,height:400),styleMask:[.borderless,.fullSizeContentView],backing:.buffered,defer:false)
        window=p
        p.title="Herdr 控制面板"
        p.level = .floating
        p.hidesOnDeactivate=false
        p.collectionBehavior=[.moveToActiveSpace,.fullScreenAuxiliary,.transient]
        p.isOpaque=false;p.backgroundColor = .clear;p.hasShadow=true
        p.isMovableByWindowBackground=true
        p.isReleasedWhenClosed=false
        p.delegate=self
        host=NSHostingView(rootView:Controls(m:model))
        host.sizingOptions=[.intrinsicContentSize]
        p.contentView=host
        p.setContentSize(host.intrinsicContentSize)
        p.center()
        sizeUpdate=model.$data.map{min(4,max(1,$0.items.count))}.removeDuplicates().receive(on:RunLoop.main).sink{[weak self] count in
            guard let self else{return}
            let old=window.frame
            let fit=host.intrinsicContentSize
            if abs(old.height-fit.height)>0.5 {
                window.setFrame(NSRect(x:old.minX,y:old.midY-fit.height/2,width:fit.width,height:fit.height),display:true)
            }
        }
        app.activate(ignoringOtherApps:true)
        p.makeKeyAndOrderFront(nil)
        #if QA
        if let output=ProcessInfo.processInfo.environment["HERDR_PREVIEW"]{
            DispatchQueue.main.asyncAfter(deadline:.now()+0.65){[self] in
                host.layoutSubtreeIfNeeded()
                let rect=host.bounds
                print("panel frame", rect,"key",p.isKeyWindow,"rows",model.data.items.count,"error",model.error); guard let rep=host.bitmapImageRepForCachingDisplay(in:rect) else {finish();return}
                host.cacheDisplay(in:rect,to:rep)
                try! rep.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:output))
                finish()
            }
        }
        #endif
    }
    func windowDidResignKey(_ notification:Notification) {
        guard !model.modal,!app.isHidden else{return}
        DispatchQueue.main.asyncAfter(deadline:.now()+0.12){ [weak self] in
            guard let self,!window.isKeyWindow,!model.modal,model.busy.isEmpty else{return}
            app.terminate(nil)
        }
    }
}
let delegate=Controller()
app.setActivationPolicy(.accessory)
app.delegate=delegate
app.run()
