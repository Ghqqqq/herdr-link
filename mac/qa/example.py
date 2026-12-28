from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlsplit
class Site(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  p=urlsplit(self.path)
  if p.path=="/jump":
   self.send_response(302);self.send_header("Location","http://localhost:19437/detail");self.end_headers();return
  if p.path=="/bad":
   self.send_response(302);self.send_header("Location","https://external.invalid/");self.end_headers();return
  if p.path=="/api/sample":
   b=b'{"result":"ready"}';mime='application/json'
  elif p.path=="/style.css":
   b=b'body{background:#111428;color:#e7eefc;font:17px -apple-system;padding:32px 25px;max-width:660px;margin:auto} header{color:#95f0cf;font-size:14px;letter-spacing:2px} h1{font-size:37px;letter-spacing:-1px;margin:18px 0}p{color:#b3c2e1;line-height:1.6}a,button{display:inline-block;background:#97ebd3;color:#0d2836;padding:14px 22px;border-radius:18px;text-decoration:none;font-weight:600}svg{width:100%;border-radius:19px;background:linear-gradient(#202e54,#453459,#e68a79);margin:28px auto 10px} b{color:#a9dfc6}';mime='text/css'
  else:
   title="页面详情" if p.path=="/detail" else "暮色工作室"
   html='''<!doctype html><html lang="zh"><meta name="viewport" content="width=device-width, initial-scale=1"><title>'''+title+'''</title><link href="/style.css" rel="stylesheet"><header>ORBIT　/　LAB</header><svg viewBox="0 0 300 160"><circle cx="204" cy="103" r="37" fill="#ffdab3"/><path d="M0 90L44 63L122 122L151 103L212 137L277 68L300 87V160H0" fill="#53446c"/><path d="M0 123L86 91L166 149L208 132L253 88L300 123V160H0" fill="#232a4d"/></svg><h1>'''+title+'''</h1><p>本地开发预览 · 测试项目</p><p id="result">等待测试数据</p><a href="/jump">查看详情</a><script>fetch('/api/sample').then(r=>r.json()).then(r=>{if(r.result==='ready')document.querySelector('#result').textContent='本地资源与接口加载成功'})</script></html>'''
   b=html.encode();mime='text/html; charset=utf-8'
  self.send_response(200);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
 import signal
 signal.signal(signal.SIGTERM,lambda *_:exit(0))
 ThreadingHTTPServer(('127.0.0.1',19437),Site).serve_forever()
