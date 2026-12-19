import {execFileSync} from 'node:child_process';

export const synthetic=()=>execFileSync('python3',['-c',`import io,sys,zipfile
b=io.BytesIO()
css='html{writing-mode:vertical-rl;-webkit-writing-mode:vertical-rl;}'
paras=''.join('<p>第'+str(i)+'段。金閣はそこにあった。美しいものは、私にとって敵であった。夕日が池の面に映り、鏡湖池の水は静かであった。</p>' for i in range(1,160))
with zipfile.ZipFile(b,'w') as z:
 z.writestr('mimetype','application/epub+zip')
 z.writestr('META-INF/container.xml','<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="i.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
 z.writestr('i.opf','<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>合成縦書き</dc:title><dc:identifier id="id">urn:x</dc:identifier><dc:language>ja</dc:language></metadata><manifest><item id="c" href="s.css" media-type="text/css"/><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/><item id="b" href="b.xhtml" media-type="application/xhtml+xml"/><item id="n" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest><spine page-progression-direction="rtl"><itemref idref="a"/><itemref idref="b"/></spine></package>')
 z.writestr('s.css',css)
 z.writestr('nav.xhtml','<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol><li><a href="a.xhtml">第一章</a></li><li><a href="b.xhtml">第二章</a></li></ol></nav></body></html>')
 for n in 'ab': z.writestr(n+'.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><link rel="stylesheet" href="s.css"/></head><body>'+paras+'</body></html>')
sys.stdout.buffer.write(b.getvalue())`]);
