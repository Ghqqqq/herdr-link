"""Check local build settings and the offline resources, without making requests."""
import pathlib as p
import plistlib
import sys
base = p.Path(__file__).resolve().parent.parent
bundle = p.Path(sys.argv[1]).resolve() if len(sys.argv)>1 else base/'Resources'
with (bundle/'Info.plist').open('rb') as f:
    data=plistlib.load(f)
expected={'100.64.0.0/10':{'NSExceptionAllowsInsecureHTTPLoads':True}}
if bundle.parent.name=='Debug-iphonesimulator':expected['127.0.0.1']={'NSExceptionAllowsInsecureHTTPLoads':True}
# Pages may be plain http, the app's own connections may not.
assert data['NSAppTransportSecurity']=={'NSAllowsArbitraryLoadsInWebContent':True,'NSExceptionDomains':expected},data['NSAppTransportSecurity']
if bundle!=base/'Resources' and data.get('DTPlatformName')=='iphoneos':
    binary=(bundle/data['CFBundleExecutable']).read_bytes()
    assert b'127.0.0.1:' not in binary and b'--fixture-port' not in binary
assert (bundle/'Icons.ttf').is_file() and (bundle/'Icons-LICENSE.txt').is_file()
print('Transport policy and resources verified:',bundle.name)
