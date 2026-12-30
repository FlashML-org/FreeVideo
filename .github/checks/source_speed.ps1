# 只读测速：不存盘，不改任何设置，最多 1 分钟、最多用 1.5 GB 流量。只打印站名、连接数、速度。整段贴进 PowerShell 回车。
$T='torch-2.13.0%2Bcu130-cp312-cp312-win_amd64.whl'; $P='changes/pika-8step/change.safetensors'
$S=[ordered]@{
 'modelscope'="https://modelscope.cn/models/FreeVideoAI/FreeVideo-MiniMax-H3-INT8/resolve/6e5788dec0d0e1ce4b0b3a015dd97cce547ec584/$P"
 'hf-mirror'="https://hf-mirror.com/FreeVideoAI/FreeVideo-MiniMax-H3-INT8/resolve/e3392c550d4851356865e33b400ce2ac2df3f3f2/$P"
 'nju'="https://mirrors.nju.edu.cn/pytorch/whl/cu130/$T"
 'sjtu'="https://mirror.sjtu.edu.cn/pytorch-wheels/cu130/$T"
 'aliyun'="https://mirrors.aliyun.com/pytorch-wheels/cu130/$T" }
foreach($k in $S.Keys){ foreach($n in 1,4){
 $len= if($n -eq 1){100000000}else{50000000}   # 1 条最多 100 MB，4 条合计最多 200 MB
 $a=@('-q','-s','--parallel','--parallel-immediate')
 for($i=0;$i -lt $n;$i++){ if($i){$a+='--next'}; $b=[long]$i*250000000; $a+=@('-s','-L','-m','5','--http1.1','-r',"$b-$($b+$len-1)",'-o','NUL','-w','%{size_download} %{http_code} %{time_total}\n',$S[$k]) }
 $r=@(& curl.exe @a 2>$null | Where-Object {$_ -match '^\d+ \d+ [\d.]+$'}); $z=0; $c=''; $max=0; $inv=[Globalization.CultureInfo]::InvariantCulture
 foreach($l in $r){ $f=$l.Split(' '); $z+=[double]$f[0]; if($f[1] -ne '000' -or -not $c){$c=$f[1]}; $sec=[double]::Parse($f[2],$inv); if($sec -gt $max){$max=$sec} }; if($max -le 0){$max=1}
 '{0}  {1} 条  {2:N2} MB/s  ({3})' -f $k,$n,($z/$max/1000000),$c } }
