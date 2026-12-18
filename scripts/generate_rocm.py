"""Explicit experimental low-level ROCm generation; automatic launcher admission is unchanged."""
import argparse,json,os,pathlib,subprocess,sys,time

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prompt',required=True);p.add_argument('--seed',type=int,default=424242)
    p.add_argument('--width',type=int,default=512);p.add_argument('--height',type=int,default=288)
    p.add_argument('--frames',type=int,default=39);p.add_argument('--work',type=pathlib.Path)
    p.add_argument('--phase',choices=['preflight','encode','sample','decode','verify'])
    a=p.parse_args();models=pathlib.Path(os.environ.get('FREEVIDEO_MODEL_ROOT','/models'))
    if not a.phase:
        manifest=json.loads((pathlib.Path(__file__).parents[1]/'containers/rocm/models.json').read_text())
        missing=[r['path'] for r in manifest['files'] if not (models/r['path']).is_file() or (models/r['path']).stat().st_size!=r['bytes']]
        if missing:raise SystemExit('Model files are missing/incomplete. Run rocm-podman.sh download first. First missing: '+missing[0])
        work=a.work or pathlib.Path('/state/output')/time.strftime('%Y%m%d-%H%M%S');work.mkdir(parents=True,exist_ok=False)
        timings={}
        for phase in ['preflight','encode','sample','decode','verify']:
            print(f'{phase}: {work}/{phase}.log',flush=True);start=time.perf_counter()
            cmd=[sys.executable,'-m','scripts.generate_rocm','--phase',phase,'--work',str(work),'--prompt',a.prompt,'--seed',str(a.seed),'--width',str(a.width),'--height',str(a.height),'--frames',str(a.frames)]
            with (work/f'{phase}.log').open('w') as log:
                result=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT)
            if result.returncode:
                print((work/f'{phase}.log').read_text()[-5000:],file=sys.stderr)
                raise SystemExit(result.returncode)
            timings[phase]=time.perf_counter()-start
        (work/'timings.json').write_text(json.dumps(timings,indent=2));print(f'Video saved: {work}/video.mp4',flush=True);return
    work=a.work
    if a.phase=='preflight':
        import torch
        from freevideo_engine.backends import get_backend
        from freevideo_engine.geometry import geometry
        if not get_backend('rocm').is_available():raise RuntimeError('Accessible ROCm GPU required')
        if torch.cuda.mem_get_info()[1]<15*2**30:raise RuntimeError('This experimental recipe requires a 16 GiB GPU')
        geometry(a.width,a.height,frames=a.frames);return
    if a.phase=='encode':
        (work/'model-paths.yaml').write_text('freevideo:\n    base_path: '+json.dumps(str(models))+'\n    text_encoders: text_encoders\n')
        request={'prompt':a.prompt,'encoder':'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors','comfy_root':os.environ['FREEVIDEO_COMFY_ROOT'],'model_paths':str(work/'model-paths.yaml'),'output':str(work/'conditioning.pt'),'gpu_budget_gb':14.,'metrics':str(work/'encoding.json')}
        path=work/'encode-request.json';path.write_text(json.dumps(request))
        os.execv(sys.executable,[sys.executable,'-m','freevideo_engine.encode_worker','--request',str(path)])
    import torch
    torch.set_num_threads(4)
    if a.phase=='sample':
        from freevideo_engine.runtime import Engine
        from freevideo_engine.backends import get_backend
        from freevideo_engine.geometry import geometry
        start=time.perf_counter()
        engine=Engine(models/'rowwise/cache',base=models/'h3-base',checkpoint=models/'stage-dmd-step-250',attention='torch-flash',linear_compute='bf16-weight-only',device_backend=get_backend('rocm'),resident_blocks=18,stream_weights=True,prefetch=True,steps=8,adaln_cache=True,adaln_disk_cache=True,inference_kernels=False,canvas=geometry(a.width,a.height,frames=a.frames))
        load=time.perf_counter()-start
        video,audio,metrics=engine.sample(work/'conditioning.pt',seed=a.seed,width=a.width,height=a.height,frames=a.frames)
        if not bool(torch.isfinite(video).all() and torch.isfinite(audio).all()):raise RuntimeError('Nonfinite latents')
        torch.save({'video':video.cpu(),'audio':audio.cpu()},work/'latents.pt');engine.close()
        (work/'sampling.json').write_text(json.dumps({'load_seconds':load,'sampling':metrics},indent=2,default=str));return
    if a.phase=='decode':
        from freevideo_engine.paths import add_vdn
        add_vdn()
        from freevideo_engine.decode import decode_to_file
        r=torch.load(work/'latents.pt',weights_only=True,map_location='cuda')
        metrics=decode_to_file(r['video'],r['audio'],work/'video.mp4',base=models/'h3-base',offload=True,prefetch=True,stream_weights=True,resident_blocks=20,linear_compute_cache=True,compile_decoder=False,artifacts_dir=work/'decoded')
        (work/'decoding.json').write_text(json.dumps(metrics,indent=2,default=str));return
    import av,numpy as np
    from freevideo_engine.geometry import geometry
    count=0
    with av.open(work/'video.mp4') as container:
        for f in container.decode(video=0):
            rgb=f.to_ndarray(format='rgb24')
            if rgb.shape!=(a.height,a.width,3) or rgb.std()<1:raise RuntimeError('Invalid/blank decoded frame')
            if count in (0,geometry(a.width,a.height,frames=a.frames)['frames']//2):f.to_image().save(work/f'frame-{count:03d}.png')
            count+=1
    if count!=geometry(a.width,a.height,frames=a.frames)['frames']:raise RuntimeError('Incorrect decoded frame count')
    with av.open(work/'video.mp4') as container:
        audio=[f.to_ndarray().astype(np.float32) for f in container.decode(audio=0)]
    if not audio or not all(np.isfinite(x).all() for x in audio):raise RuntimeError('Invalid/missing audio')
    (work/'verification.json').write_text(json.dumps({'frames':count,'audio_finite':True,'video':str(work/'video.mp4')},indent=2))

if __name__=='__main__':main()
