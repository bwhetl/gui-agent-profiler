import subprocess,json,time
from pathlib import Path
import imageio_ffmpeg
root=Path.cwd()/'results/insight_demo_20261105';f=imageio_ffmpeg.get_ffmpeg_exe()
with (root/'encode.log').open('w',encoding='utf-8') as log:
 subprocess.run([f,'-y','-f','concat','-safe','0','-i',str(root/'concat.txt'),'-c','copy',str(root/'Insight演示-原速.webm')],stdout=log,stderr=log,check=True)
 cmd=[f,'-y','-f','concat','-safe','0','-i',str(root/'concat.txt'),'-filter_complex','[0:v]split=2[a][b];[a]setpts=(PTS-STARTPTS)/5,fps=20[v5];[b]setpts=(PTS-STARTPTS)/10,fps=20[v10]']
 for label,out in [('v5','Insight演示-5倍.mp4'),('v10','Insight演示-10倍.mp4')]:cmd+=['-map','['+label+']','-an','-c:v','libx264','-preset','veryfast','-crf','21','-threads','6','-pix_fmt','yuv420p','-movflags','+faststart',str(root/out)]
 subprocess.run(cmd,stdout=log,stderr=log,check=True)
print('原速、5倍、10倍均已生成')
