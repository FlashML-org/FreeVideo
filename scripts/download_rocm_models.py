"""Download the pinned minimal eight-step model set, checking content while streaming."""
import hashlib,json,os,pathlib,urllib.request

def main():
    root=pathlib.Path(os.environ.get('FREEVIDEO_MODEL_ROOT','/models'))
    manifest=json.loads((pathlib.Path(__file__).parents[1]/'containers/rocm/models.json').read_text())
    print(f"Pinned model set: {manifest['total_bytes']/1e9:.2f} GB. Destination: {root}",flush=True)
    for i,row in enumerate(manifest['files'],1):
        path=root/row['path'];path.parent.mkdir(parents=True,exist_ok=True)
        print(f"[{i}/{len(manifest['files'])}] {row['path']}",flush=True)
        sha=hashlib.sha256();git=hashlib.sha1(f"blob {row['bytes']}\0".encode())
        if path.exists():
            source=path.open('rb');temporary=None
        else:
            source=urllib.request.urlopen(row['url'],timeout=120)
            temporary=path.with_name(path.name+'.part');target=temporary.open('wb')
        count=0
        try:
            with source:
                while chunk:=source.read(8*1024*1024):
                    count+=len(chunk);sha.update(chunk);git.update(chunk)
                    if temporary is not None:target.write(chunk)
        finally:
            if temporary is not None:target.close()
        expected=row.get('sha256')
        valid=count==row['bytes'] and (sha.hexdigest()==expected if expected else git.hexdigest()==row['git_blob'])
        if not valid:raise RuntimeError('Model size/checksum mismatch: '+row['path'])
        if temporary is not None:temporary.replace(path)
    print('All model files verified.',flush=True)

if __name__=='__main__':main()
