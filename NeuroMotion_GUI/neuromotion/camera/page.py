"""DECXIN recording workspace. Tk never owns the SDK handle."""
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import cv2

from ..paths import app_root
from ..ui_layout import Flow, Scroller
from .recorder import Recorder
from .recording import decode


class CameraPage(ttk.Frame):
    def __init__(self, parent, host):
        super().__init__(parent, padding=10)
        self.host = host
        self.engine = self.worker = self.pending = self.last_packet = None
        self.settings = self.last_result = None
        self.size = tk.StringVar(value='1280 × 960')
        self.rate = tk.StringVar(value='120')
        self.pad = tk.StringVar(value='250')
        self.path = tk.StringVar(value=str(app_root()/'recordings'))
        self.name = tk.StringVar()
        self.name.trace_add('write', self.rename)
        self.remote = tk.BooleanVar(value=True)
        self.exposure = tk.StringVar(value='1000')
        self.gain = tk.StringVar(value='110')
        self.state = tk.StringVar(value='未连接')
        self.note = tk.StringVar(value='先选择录制规格，再连接相机。')
        self.params = tk.StringVar(value='连接后读取设备参数')
        self.locked = []

        bar = Flow(self)
        bar.pack(fill='x',pady=(0,8))
        self.connect = ttk.Button(bar,text='连接相机',command=self.toggle)
        self.action = ttk.Button(bar,text='开始录制',style='Accent.TButton',state='disabled',
                                 command=lambda:self.send('STOP' if self.recording else 'START'))
        ttk.Label(bar,textvariable=self.state,style='Section.TLabel')
        side = Scroller(self,width=294,padding=6)
        side.pack(side='left',fill='y',padx=(0,10))
        panel = side.content

        def section(title):
            group = ttk.LabelFrame(panel,text=title,padding=8)
            group.pack(fill='x',pady=(0,10))
            group.columnconfigure(1,weight=1)
            return group

        def field(group,title,var,values=None,editable=True):
            row = group.grid_size()[1]
            ttk.Label(group,text=title).grid(row=row,column=0,sticky='w',pady=4,padx=(0,6))
            if values:
                w = ttk.Combobox(group,values=values,state='normal' if editable else 'readonly',
                                 textvariable=var,width=14)
            else:
                w = ttk.Entry(group,textvariable=var,width=12)
            w.grid(row=row,column=1,sticky='ew')
            return w

        g = section('01   录制规格')
        self.locked.extend([field(g,'分辨率',self.size,('1280 × 960','800 × 600','640 × 480','320 × 240'),False),
                            field(g,'帧率 fps',self.rate,(10,15,24,25,30,50,60,90,100,120)),
                            field(g,'首尾缓冲 ms',self.pad)])
        remote = ttk.Checkbutton(g,text='本机 TCP 控制 · 18765',variable=self.remote)
        remote.grid(row=3,columnspan=2,sticky='w',pady=4)
        self.locked.append(remote)
        ttk.Label(g,text='120 fps 自由运行。低帧率使用软件定频，初始曝光 1000 μs、增益 110。断开后可更改规格。',
                  wraplength=240,style='Muted.TLabel').grid(row=4,columnspan=2,sticky='w')
        g = section('02   保存位置')
        self.name_entry = field(g,'Block 名',self.name)
        ttk.Label(g,text='留空按时间命名，不含扩展名',style='Muted.TLabel').grid(row=1,columnspan=2,sticky='w')
        path = ttk.Entry(g,textvariable=self.path,width=20)
        path.grid(row=2,columnspan=2,sticky='ew',pady=5)
        browse = ttk.Button(g,text='选择保存目录',command=self.browse)
        browse.grid(row=3,columnspan=2,sticky='ew')
        self.locked.extend([path,browse])
        g = section('03   曝光与增益')
        self.manual = [field(g,'曝光 μs',self.exposure),field(g,'增益',self.gain)]
        ttk.Label(g,textvariable=self.params,style='Muted.TLabel').grid(row=2,columnspan=2,sticky='w')
        for i,(label,cmd) in enumerate([('应用手动参数',self.apply),('恢复启动时参数',lambda:self.send('RESTORE'))]):
            w = ttk.Button(g,text=label,command=cmd)
            w.grid(row=i+3,columnspan=2,sticky='ew',pady=(5,0))
            self.manual.append(w)
            w.state(['disabled'])
        footer = ttk.Label(self,textvariable=self.note,width=1)
        footer.pack(side='bottom',fill='x',pady=5)
        footer.bind('<Configure>',lambda e:footer.configure(wraplength=max(100,e.width-4)))
        self.canvas = tk.Canvas(self,background='#132233',highlightthickness=0,width=1,height=1)
        self.canvas.pack(fill='both',expand=True)
        self.canvas.bind('<Configure>',self.resize)
        self.blank()

    def blank(self):
        self.canvas.delete('all')
        self.canvas.create_text(0,0,text='DECXIN CAMERA  ·  等待连接',fill='#c2d2e2',tags='hint')
        self.resize()

    def resize(self,event=None):
        self.canvas.coords('hint',self.canvas.winfo_width()/2,self.canvas.winfo_height()/2)
        self.last_packet = None

    def browse(self):
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.path.set(folder)

    def rename(self,*args):
        if self.engine:
            self.engine.name = self.name.get().strip()

    @property
    def recording(self):
        return self.engine is not None and self.engine.state in ('recording','finishing')

    def toggle(self):
        if self.worker:
            if not self.recording:
                self.engine.quit.set()
                self.connect.state(['disabled'])
            return
        try:
            size = tuple(map(int,self.size.get().split('×')))
            if not self.path.get().strip():
                raise ValueError('请选择保存目录')
            self.engine = Recorder(int(self.pad.get()),size,int(self.rate.get()),
                                   Path(self.path.get()).resolve(), self.name.get().strip(),self.remote.get())
        except (ValueError,OSError) as exc:
            messagebox.showwarning('检查录制规格',str(exc),parent=self)
            return
        for w in self.locked:
            w.state(['disabled'])
        self.settings = self.last_result = None
        self.note.set('正在打开相机…')
        self.worker = threading.Thread(target=self.engine.run,name='DECXIN')
        self.worker.start()
        self.poll()

    def send(self,text):
        if self.engine and not self.pending:
            self.pending = self.engine.submit(text)
            self.action.state(['disabled'])

    def apply(self):
        self.send(f'SET {self.exposure.get()} {self.gain.get()}')

    def poll(self):
        try:
            self.update_status()
        finally:
            if self.worker:
                self.after(66,self.poll)

    def update_status(self):
        e = self.engine
        if not self.worker.is_alive():
            self.worker = self.pending = self.engine = None
            self.blank()
            for w in self.locked+[self.name_entry,self.connect]:
                w.state(['!disabled'])
            for w in self.manual+[self.action]:
                w.state(['disabled'])
            self.connect.configure(text='连接相机')
            self.action.configure(text='开始录制')
            self.state.set('未连接')
            self.params.set('连接后读取设备参数')
            self.note.set('连接或录制失败 · '+e.error if e.error else '相机已断开')
            self.host._log(self.note.get())
            return
        if self.pending and not self.pending.reply.empty():
            reply = self.pending.reply.get_nowait()
            self.pending = None
            if not reply['ok']:
                messagebox.showwarning('操作未执行',reply['error'],parent=self)
        st = e.status
        state = st['state']
        ready = state == 'ready' and not self.pending and not e.quit.is_set()
        label = {'opening':'连接中','warming':'预热中','ready':'就绪','recording':'录制中','finishing':'正在保存'}[state]
        if state=='ready' and not st['rate_ok']:
            label='等待帧率稳定'
        self.state.set(f"{label}   ·   实收 {st['fps']:.1f} / {e.target} fps   ·   {st['frames']} 帧")
        self.connect.configure(text='断开相机')
        self.connect.state(['disabled'] if self.recording or self.pending or e.quit.is_set() else ['!disabled'])
        self.action.configure(text='停止录制' if self.recording else '开始录制')
        enabled = (ready and st['rate_ok']) or (state=='recording' and not self.pending)
        self.action.state(['!disabled'] if enabled else ['disabled'])
        for w in self.manual+[self.name_entry]:
            w.state(['!disabled'] if ready else ['disabled'])
        if st['settings'] and self.settings != st['settings']:
            self.settings = s = st['settings']
            self.params.set('自动曝光' if s['exposure']['flags']==1 else '手动曝光')
            self.exposure.set(str(s['shutter_us']))
            self.gain.set(str(s['uvc_gain']['value']))
        if self.recording:
            self.note.set('正在保存 · '+str(st['video']))
        elif st['last_result'] and st['last_result'] is not self.last_result:
            self.last_result = st['last_result']
            self.note.set(f"已保存 {self.last_result['frames']} 帧 · {st['video']}")
            self.host._log(self.note.get())
        elif ready and not st['rate_ok']:
            self.note.set('实收偏差超过 5%，请尝试缩短手动曝光或调整帧率。')
        elif ready and not st['last_result']:
            self.note.set('AVI 原码录制 · 逐帧时间及参数保存在 camera_logs 子目录')
        if self.winfo_ismapped() and e.latest and e.latest is not self.last_packet:
            self.last_packet = e.latest
            try:
                image = decode(e.mode,self.last_packet)
            except (ValueError,cv2.error):
                self.note.set('预览解码失败')
                return
            h,w = image.shape[:2]
            cw,ch = self.canvas.winfo_width(),self.canvas.winfo_height()
            scale = min(cw/w,ch/h)
            x,y = max(1,int(w*scale)),max(1,int(h*scale))
            rgb = cv2.cvtColor(cv2.resize(image,(x,y)),cv2.COLOR_BGR2RGB)
            self.photo = tk.PhotoImage(data=f'P6 {x} {y} 255\n'.encode()+rgb.tobytes(),format='PPM')
            self.canvas.delete('all')
            self.canvas.create_image(cw/2,ch/2,image=self.photo)

    def worker_wait_for_close(self):
        import time
        until = time.monotonic()+8
        while self.worker.is_alive() and self.engine.state == 'finishing':
            if time.monotonic() >= until:
                raise RuntimeError('相机仍在写入，请稍后再关闭')
            time.sleep(.05)

    def shutdown(self):
        if not self.worker:
            return
        if self.engine.state == 'recording':
            self.engine.submit('STOP').reply.get(timeout=8)
        if self.engine.state == 'finishing':
            self.worker_wait_for_close()
        self.engine.quit.set()
        self.worker.join(timeout=10)
        if self.worker.is_alive():
            raise RuntimeError('相机尚未释放，请稍后再关闭')
