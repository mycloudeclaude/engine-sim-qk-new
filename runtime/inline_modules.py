#!/usr/bin/env python3
"""把包里的 Lua 模块（lib/*.lua、engine/*/engine.lua）塞进 main.lua 的模块表。
JS 转换来的 main.lua 里全局 require 是 jsrt 的（只认 import），包里的 .lua 读不到；放进 ____modules 就能 require。
源文件还是单独的 .lua（以后做成公共模块直接搬走），改了以后重新跑一次这个脚本。"""
import re, sys, os, glob
pkg = sys.argv[1]
p = os.path.join(pkg, 'main.lua'); s = open(p, encoding='utf-8').read()
B, E = '-- @@QK-MODULES-BEGIN\n', '-- @@QK-MODULES-END\n'
s = re.sub(re.escape(B) + '.*?' + re.escape(E), '', s, flags=re.S)
files = sorted(glob.glob(os.path.join(pkg, 'lib', '*.lua'))) + sorted(glob.glob(os.path.join(pkg, 'engine', '*', 'engine.lua')))
block = B
for f in files:
    name = os.path.relpath(f, pkg)[:-4].replace(os.sep, '/')
    block += '["%s"] = function(...)\n%s\nend,\n' % (name, open(f, encoding='utf-8').read())
block += E
anchor = '}\nrawset(_G, "__qkJsRequire", require)'
assert anchor in s
s = s.replace(anchor, block + anchor, 1)
open(p, 'w', encoding='utf-8').write(s)
print('inlined', len(files), 'modules:', ', '.join(os.path.relpath(f, pkg) for f in files))
