"""Print text around regex hits in a (large, minified) file.
Usage: python -I tools/find.py FILE REGEX [WIDTH=300] [MAX=20]"""
import sys,re
path,pat=sys.argv[1],sys.argv[2]; w=int(sys.argv[3]) if len(sys.argv)>3 else 300; mx=int(sys.argv[4]) if len(sys.argv)>4 else 20
s=open(path,encoding='utf-8',errors='replace').read()
for i,m in enumerate(re.finditer(pat,s)):
    if i>=mx: break
    print(f'--- @{m.start()}'); print(s[max(0,m.start()-w):m.end()+w])
