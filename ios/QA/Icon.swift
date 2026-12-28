import AppKit
// Full-bleed, opaque sRGB iOS icon. Coordinates use a 1024-point square.
let size=1024
let space=CGColorSpace(name:CGColorSpace.sRGB)!
let ctx=CGContext(data:nil,width:size,height:size,bitsPerComponent:8,bytesPerRow:0,space:space,bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue)!
func color(_ hex:Int)->CGColor{CGColor(colorSpace:space,components:[CGFloat((hex>>16)&255)/255,CGFloat((hex>>8)&255)/255,CGFloat(hex&255)/255,1])!}
let sky=CGGradient(colorsSpace:space,colors:[color(0x161a35),color(0xef8093),color(0x584796),color(0x161836)] as CFArray,locations:[0,0.33,0.57,1])!
ctx.drawLinearGradient(sky,start:.zero,end:.init(x:0,y:1024),options:[])
ctx.setFillColor(color(0xffddaa));ctx.fillEllipse(in:.init(x:575,y:250,width:224,height:224))
func ridge(_ line:[CGPoint],_ hex:Int){
    ctx.beginPath();ctx.move(to:.zero)
    for p in line{ctx.addLine(to:p)}
    ctx.addLine(to:.init(x:1024,y:0));ctx.closePath();ctx.setFillColor(color(hex));ctx.fillPath()
}
ridge([.init(x:0,y:420),.init(x:243,y:310),.init(x:372,y:350),.init(x:548,y:282),.init(x:895,y:372),.init(x:1024,y:317)],0x725aa7)
ridge([.init(x:0,y:356),.init(x:168,y:329),.init(x:418,y:228),.init(x:603,y:259),.init(x:721,y:290),.init(x:916,y:389),.init(x:1024,y:462)],0x43336f)
ridge([.init(x:0,y:293),.init(x:322,y:225),.init(x:529,y:172),.init(x:798,y:244),.init(x:1024,y:354)],0x1e2248)
ctx.setStrokeColor(color(0xe3fffc));ctx.setLineWidth(91);ctx.setLineJoin(.round);ctx.setLineCap(.round)
ctx.move(to:.init(x:265,y:741));ctx.addLine(to:.init(x:433,y:601));ctx.addLine(to:.init(x:265,y:461));ctx.strokePath()
ctx.setStrokeColor(color(0x9cebd4));ctx.setLineWidth(84)
ctx.move(to:.init(x:557,y:567));ctx.addLine(to:.init(x:756,y:567));ctx.strokePath()
ctx.setFillColor(color(0xe3ddff))
for (a,b,r) in [(678,804,16),(802,702,8),(482,867,8),(174,535,10)]{
  ctx.fillEllipse(in:.init(x:a-r,y:b-r,width:2*r,height:2*r))
}
let dst=URL(fileURLWithPath:"Resources/Assets.xcassets/AppIcon.appiconset/AppIcon.png")
let ref=CGImageDestinationCreateWithURL(dst as CFURL,"public.png" as CFString,1,nil)!
CGImageDestinationAddImage(ref,ctx.makeImage()!,nil)
precondition(CGImageDestinationFinalize(ref))
