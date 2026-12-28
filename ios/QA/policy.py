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
    assert b'--fixture-port' not in binary and b'ws://127.0.0.1:' not in binary
    if b'HLNodeStart' in binary:
        # Four packed Go string-table entries in the pinned arm64 archive.
        # Remove each exactly once. A new occurrence or changed context must
        # be reviewed on toolchain or module upgrades, even inside Go.
        assert (bundle/'Node-LICENSE.txt').is_file()
        for packed in (b'Weekday(127.0.0.1:127.3.3.40', b'no messages127.0.0.1:0object name',
                       b'multipathtcp127.0.0.1:53pointtopoint', b'X-Forwarded-Protohttp://127.0.0.1:only POST allowed'):
            assert binary.count(packed)==1
            binary=binary.replace(packed,b'',1)
    assert b'127.0.0.1:' not in binary
assert (bundle/'Icons.ttf').is_file() and (bundle/'Icons-LICENSE.txt').is_file()
print('Transport policy and resources verified:',bundle.name)
