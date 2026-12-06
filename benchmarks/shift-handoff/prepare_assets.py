"""从已缓存 npm tgz 离线安装 SVG-Edit 的发行目录，并生成仅本机使用的路径。"""
import argparse,base64,hashlib,json,shutil,tarfile,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent
INTEGRITY='sha512-+miJUrUabSZCIscDsyZHRpg+EmVcMUOP11mPSgH4bh768bGmE43CdHuB5uYAWDulb5E7zuq+UTJIjjKG3tiHhA=='
def install(archive):
    sha=hashlib.sha512()
    with archive.open('rb') as f:
        while block:=f.read(1024*1024):sha.update(block)
    if 'sha512-'+base64.b64encode(sha.digest()).decode()!=INTEGRITY:
        raise ValueError('npm 发行包 SHA512 不匹配')
    dest=ROOT/'.local'/'svgedit-7.3.8';dest.parent.mkdir(exist_ok=True)
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            build=Path(temp)/'build';build.mkdir()
            with tarfile.open(archive,'r:gz') as tgz:
                for ent in tgz:
                    n=ent.name
                    if not (n.startswith('package/dist/editor/') or n in ('package/LICENSE-MIT.txt','package/licenseInfo.json','package/AUTHORS')):continue
                    path=(build/'vendor'/n).resolve()
                    if not path.is_relative_to(build.resolve()) or not (ent.isdir() or ent.isfile()):raise ValueError(n)
                    if ent.isdir():path.mkdir(parents=True,exist_ok=True);continue
                    path.parent.mkdir(parents=True,exist_ok=True)
                    with tgz.extractfile(ent) as src,path.open('wb') as dst:shutil.copyfileobj(src,dst)
            if not (build/'vendor/package/dist/editor/index.html').is_file():raise ValueError('缺少入口')
            manifest={str(p.relative_to(build)):hashlib.sha256(p.read_bytes()).hexdigest() for p in build.rglob('*') if p.is_file()}
            (build/'manifest.json').write_text(json.dumps(manifest,sort_keys=True,indent=2),encoding='utf8')
            build.rename(dest)
    for name,want in json.loads((dest/'manifest.json').read_text('utf8')).items():
        if hashlib.sha256((dest/name).read_bytes()).hexdigest()!=want:raise ValueError('本地静态文件完整性不匹配: '+name)
    (ROOT/'editor_release.txt').write_text(str(dest)+'\n',encoding='utf8')
    print('已校验并安装 SVG-Edit 7.3.8：'+str(dest))
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--archive',type=Path,required=True);install(ap.parse_args().archive)

