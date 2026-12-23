"""Block workbench and experiment dataset playback."""
from collections import deque
import json
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np

from .calibration import Undistorter, calibrate_intrinsics_video
from .experiment import DIRECTION_LABELS, VIDEO_FILE_TYPES, discover
from .experiment_run import STAGES, read_json, run_experiment
from .frame_access import TimedFrameReader, indexed_frame
from .named_tracking import LABELS
from .marker_edits import save_point
from .paths import app_root
from .session import write_json
from .workbench_state import preflight
from .trial_dataset import DEFAULT_WINDOW_S, TrialDataset, dataset_destination
from .ui_layout import Flow, Scroller


COLORS = ('#60ddf5', '#75ef91', '#ffe171', '#ef9bff', '#ff9b83')
FIELD_LABELS = {'import':'读取刺激记录，按刺激串划分 Trial', 'video':'视频、标定与追踪',
                'sync':'TTL 对齐', 'dataset':'写入数据集'}


def _show(canvas, frame, zoom=1.0):
    h, w = frame.shape[:2]
    scale = max(.05, min(canvas.winfo_width()/w, canvas.winfo_height()/h))*zoom
    new = cv2.resize(frame, (max(1, round(w*scale)),max(1, round(h*scale))))
    rgb = cv2.cvtColor(new, cv2.COLOR_BGR2RGB)
    canvas.photo = tk.PhotoImage(data=f'P6 {rgb.shape[1]} {rgb.shape[0]} 255\n'.encode()+rgb.tobytes(), format='PPM')
    canvas.delete('all')
    canvas.create_image(0,0,image=canvas.photo,anchor='nw')
    canvas.configure(scrollregion=(0,0,rgb.shape[1],rgb.shape[0]))
    return scale


class ExperimentPage(ttk.Frame):
    def __init__(self, parent, host):
        super().__init__(parent, padding=10)
        self.host = host
        self.settings = {'blocks': {}}
        self.selected = set()
        self.states = {}
        self.dirty = False
        self.tables = None
        self.blocks = []
        self.frame = None
        self.show_tracking = tk.BooleanVar(value=True)
        self.tracking_frames = deque(maxlen=1)
        self.tracking_timer = None
        self.scale = 1.
        self.active_key = None
        self.output = tk.StringVar(value=str(app_root()/'output'/'experiment'))
        self.frame_number = tk.IntVar(value=0)
        self.zoom = tk.DoubleVar(value=1.)
        self.mode = tk.StringVar(value='点选五点')
        self.hint = tk.StringVar(value='选择实验目录，查看 Block 第一帧。')
        self.before_s = tk.DoubleVar(value=DEFAULT_WINDOW_S)
        self.after_s = tk.DoubleVar(value=DEFAULT_WINDOW_S)
        self.flags = {step:tk.BooleanVar(value=True) for step in STAGES}
        bottom = ttk.Frame(self)
        bottom.pack(side='bottom',fill='x',pady=(4,0))
        self.toggle = ttk.Button(bottom,text='文件与设置',command=self.toggle_panel)
        self.toggle.pack(side='left')
        self.summary = tk.StringVar(value='请选择实验目录')
        ttk.Label(bottom,textvariable=self.summary,width=1).pack(fill='x',expand=True,padx=8)
        self.rail = ttk.Frame(self)
        self.rail.pack(side='left',fill='y',padx=(0,8))
        self.primary = ttk.Button(self.rail,style='Accent.TButton',text='检查与运行 (0)',command=self.run)
        self.primary.pack(side='bottom',fill='x',pady=(6,0))
        self.sidebar = Scroller(self.rail, width=228)
        self.sidebar.pack(fill='both',expand=True)
        panel = self.sidebar.content
        ttk.Label(panel,text='01    文件配对',style='Section.TLabel').pack(anchor='w',pady=6)
        ttk.Button(panel,text='选择实验目录',command=self.open_folder).pack(fill='x')
        ttk.Button(panel,text='选择参数表…',command=self.choose_tables).pack(fill='x')
        list_host = ttk.Frame(panel)
        list_host.pack(fill='x',pady=5)
        self.list = tk.Listbox(list_host,selectmode='browse',height=7,width=26,exportselection=False,
                               selectbackground='#165DB3',relief='flat',activestyle='none')
        scroll = ttk.Scrollbar(list_host,command=self.list.yview)
        scroll.pack(side='right',fill='y')
        self.list.configure(yscrollcommand=scroll.set)
        self.list.pack(fill='x',expand=True)
        self.queue_text = tk.StringVar()
        self.queue_label = ttk.Label(panel,textvariable=self.queue_text,width=1,wraplength=220,style='Section.TLabel')
        self.queue_label.pack(fill='x')
        self.queue_label.bind('<Configure>',lambda event:self.queue_label.configure(
            wraplength=max(1,event.width-4)))
        self.list.bind('<<ListboxSelect>>',lambda _:self.preview())
        self.list.bind('<space>',lambda _:self.mark())
        self.list.bind('<Return>',lambda _:self.show_panel(False))
        self.list.bind('<Button-1>',self.pick_row)
        batch = ttk.Frame(panel)
        batch.pack(fill='x')
        for index,(name,action) in enumerate([('全选',lambda:self.select_keys(b.key for b in self.blocks)),
                                             ('取消全选',lambda:self.select_keys([])),('选择失败项',self.failures)]):
            batch.columnconfigure(index,weight=1,uniform='batch')
            ttk.Button(batch,text=name,command=action,padding=(2,5)).grid(row=0,column=index,sticky='ew')
        ttk.Button(panel,text='配对详情与队列',command=self.inventory).pack(fill='x')
        ttk.Label(panel,text='02    视频标注',style='Section.TLabel').pack(anchor='w',pady=6)
        for title, command in (('保存标注设置',self.save_settings),('加载标注设置',self.open_settings),
                               ('用标定视频计算内参…',self.calibrate),('加载内参 JSON…',self.choose_intrinsics)):
            ttk.Button(panel,text=title,command=command).pack(fill='x',pady=2)
        ttk.Label(panel,text='03    预处理设置',style='Section.TLabel').pack(anchor='w',pady=6)
        for stage, flag in self.flags.items():
            ttk.Checkbutton(panel,text=FIELD_LABELS[stage],variable=flag).pack(anchor='w',pady=3)
        ttk.Checkbutton(panel,text='处理时预览追踪',variable=self.show_tracking).pack(anchor='w',pady=3)
        window = ttk.Frame(panel)
        window.pack(fill='x',pady=5)
        window.columnconfigure(2, weight=1)
        for index,(title,value) in enumerate((('首脉冲前 (s)',self.before_s),('末脉冲后 (s)',self.after_s))):
            ttk.Label(window,text=title).grid(row=index,column=0,sticky='w')
            ttk.Entry(window,textvariable=value,width=4,justify='center').grid(row=index,column=1,padx=3,pady=2)
        ttk.Button(window,text='应用到所选 Block',command=self.apply_window,padding=(3,5)).grid(
            row=0,column=2,rowspan=2,sticky='nsew')
        view = self.view = ttk.Frame(self)
        self.compact = None
        self.bind('<Configure>',self.resize)
        self.primary.state(['disabled'])
        view.pack(fill='both',expand=True)
        row = ttk.Frame(view)
        row.pack(fill='x')
        ttk.Entry(row,textvariable=self.output).pack(side='left',fill='x',expand=True)
        ttk.Button(row,text='输出目录…',command=self.choose_output).pack(side='left')
        row = self.annotation_bar = Flow(view)
        row.pack(fill='x',pady=4)
        ttk.Label(row,text='帧')
        ttk.Spinbox(row,from_=0,to=999999,width=7,textvariable=self.frame_number,command=self.preview)
        ttk.Button(row,text='跳转',command=self.preview)
        ttk.Combobox(row,values=('点选五点','框选 LED'),textvariable=self.mode,state='readonly',width=10)
        tools = ttk.Menubutton(row,text='标注操作')
        menu = tk.Menu(tools,tearoff=False)
        tools.configure(menu=menu)
        for title,action in [('撤销末点',self.undo),('清空本帧点',self.clear),('设为标定帧',self.set_plane)]:
            menu.add_command(label=title,command=action)
        self.canvas_menu = menu
        self.checked = tk.BooleanVar()
        ttk.Checkbutton(row,text='五点已核对',command=self.confirm,variable=self.checked)
        image = ttk.Frame(view)
        image.pack(fill='both',expand=True)
        self.canvas = tk.Canvas(image,background='#132233',highlightthickness=0)
        self.canvas.configure(width=1,height=1)
        self.overlay = tk.Canvas(self.canvas, background='#132233', highlightthickness=0)
        bar = ttk.Scrollbar(image,orient='vertical',command=self.canvas.yview)
        bar.pack(side='right',fill='y')
        self.canvas.pack(side='left',fill='both',expand=True)
        self.canvas.configure(yscrollcommand=bar.set)
        horizontal = ttk.Scrollbar(view,orient='horizontal',command=self.canvas.xview)
        horizontal.pack(fill='x',before=image,side='bottom')
        self.canvas.configure(xscrollcommand=horizontal.set)
        self.canvas.bind('<Configure>',lambda _:self.draw())
        self.canvas.bind('<Button-1>',self.click)
        self.anchor = None
        self.canvas.bind('<B1-Motion>',self.drag_led)
        self.canvas.bind('<ButtonRelease-1>',self.release)
        self.canvas.bind('<Escape>',lambda _:self.cancel_led())
        controls = ttk.Frame(view)
        controls.pack(fill='x',before=image,side='bottom')
        ttk.Scale(controls,from_=1,to=3,variable=self.zoom,command=lambda _:self.draw()).pack(fill='x')
        ttk.Label(view,textvariable=self.hint,width=1).pack(fill='x',before=image,side='bottom')
        self.canvas.bind('<MouseWheel>',self.wheel)

    def wheel(self,event):
        if self.anchor is not None:
            return 'break'
        self.zoom.set(min(3,max(1,self.zoom.get()+(.2 if event.delta>0 else -.2))))
        self.draw()
        return 'break'

    def resize(self,event):
        panel = self.sidebar.content.winfo_reqwidth()
        compact = event.width < panel+550
        if self.compact != compact:
            self.compact = compact
            self.show_panel(not compact or self.frame is None)
        self.sidebar.canvas.configure(width=panel)

    def show_panel(self,visible):
        self.rail.pack_forget()
        self.view.pack_forget()
        if visible:
            self.rail.pack(side='left',fill='both',expand=self.compact,padx=(0,8))
        if not visible or not self.compact:
            self.view.pack(fill='both',expand=True)
        self.toggle.configure(text=('返回标注' if self.compact else '收起设置') if visible else '文件与设置')

    def toggle_panel(self):
        self.show_panel(not self.rail.winfo_manager())

    def lock(self, busy):
        if busy:
            self.locked = []
            def visit(parent):
                for w in parent.winfo_children():
                    if isinstance(w,(ttk.Button,ttk.Menubutton,ttk.Entry,ttk.Checkbutton,ttk.Scale)) and w!=self.toggle:
                        if not w.instate(['disabled']):
                            self.locked.append(w)
                            w.state(['disabled'])
                    visit(w)
            visit(self)
        else:
            for w in self.locked:
                w.state(['!disabled'])
        self.list.configure(state='normal')
        self.refresh()

    def select_keys(self, keys):
        self.selected = set(keys)
        self.refresh()

    def failures(self):
        self.select_keys(k for k,v in self.states.items() if v in ('失败','同步失败'))

    def pick_row(self, event):
        if self.host.busy or not self.blocks:
            return 'break'
        index = self.list.nearest(event.y)
        bounds = self.list.bbox(index)
        if not bounds or not bounds[1] <= event.y < bounds[1]+bounds[3]:
            return 'break'
        self.list.focus_set()
        self.list.selection_clear(0, 'end')
        self.list.selection_set(index)
        self.list.activate(index)
        self.mark()
        if self.active_key != self.blocks[index].key:
            self.preview()
        return 'break'

    def mark(self):
        if not self.host.busy and self.list.curselection():
            self.selected.symmetric_difference_update([self.blocks[self.list.curselection()[0]].key])
            self.refresh()
        return 'break'

    def refresh(self):
        self.list.configure(state='normal')
        picked = self.list.curselection()
        pos = self.list.yview()[0]
        self.list.delete(0,'end')
        for b in self.blocks:
            mark = '☑' if b.key in self.selected else '□'
            self.list.insert('end',f'{mark} {b.name}  {self.states.get(b.key,"")}')
        if picked:
            self.list.selection_set(picked[0])
            self.list.activate(picked[0])
        self.list.yview_moveto(pos)
        n = len(self.selected)
        queued = [b.name.split('_')[-1] for b in self.blocks if b.key in self.selected]
        self.queue_text.set(f'批处理队列 · {n} 项   '+ '   '.join(queued[:5])+(' …' if n>5 else '') if n>1 else '')
        self.primary.configure(text=f'检查与运行 ({n})',state='normal' if n else 'disabled')
        if self.host.busy:
            self.primary.state(['disabled'])
            self.list.configure(state='disabled')
        self.summary.set(('批处理队列' if n>1 else '数据预处理')+f' · 已选 {n} · 预览 {self.active_key or "—"}')

    def dialog(self,title,lines,actions=()):
        window = tk.Toplevel(self)
        window.title(title)
        window.transient(self.winfo_toplevel())
        window.geometry(f'{min(820,self.winfo_screenwidth()-60)}x{min(480,self.winfo_screenheight()-100)}')
        bar = Flow(window)
        bar.pack(side='bottom',fill='x',padx=8,pady=8)
        def invoke(fn):
            window.destroy()
            fn()
        ttk.Button(bar,text='返回',command=window.destroy)
        for label,fn in actions:
            ttk.Button(bar,text=label,command=lambda f=fn:invoke(f))
        box = tk.Text(window,wrap='word',padx=14,pady=12,relief='flat')
        scroll = ttk.Scrollbar(window,command=box.yview)
        scroll.pack(side='right',fill='y')
        box.configure(yscrollcommand=scroll.set)
        box.pack(fill='both',expand=True)
        box.insert('end','\n\n'.join(lines))
        box.configure(state='disabled')
        window.bind('<Escape>',lambda _:window.destroy())
        window.grab_set()
        box.focus_set()

    def inventory(self):
        lines = [f'{b.key}  {self.states.get(b.key,"")}\n{b.video.name}  ·  {b.csv.name}  ·  {b.table.name}' for b in self.blocks]
        problems = []
        for item in getattr(self,'issues',[]):
            missing = [name for name in ('video','csv','tables') if not item[name]]
            reason = item.get('reason') or ('缺少 '+', '.join(missing) if missing else '参数表冲突')
            problems.append(f"{item['block']} · {reason} · {item['tables']}")
        actions = [('仅看问题',lambda:self.dialog('配对问题',problems))] if problems else []
        self.dialog('配对详情与队列',problems+lines,actions)

    def discard(self):
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel('未保存标注','保存当前实验设置？选择否将放弃未保存的更改。',parent=self)
        return answer is False or (answer and self.save_settings())

    def open_folder(self):
        if self.host.busy:
            return
        path = filedialog.askdirectory(parent=self)
        if path and self.discard():
            self.blocks = []
            self.issues = []
            self.frame = self.active_key = None
            self.canvas.delete('all')
            self.list.delete(0,'end')
            self.settings = {'blocks':{}}
            self.dirty = False
            self.states.clear()
            self.selected.clear()
            self.folder = Path(path)
            self.tables = None
            self.scan()

    def choose_tables(self):
        if not hasattr(self,'folder'):
            return
        paths = filedialog.askopenfilenames(parent=self,initialdir=self.folder,filetypes=[('CSV','*.csv')])
        if paths:
            self.tables = paths
            self.scan()

    def scan(self):
        folder,tables = self.folder,self.tables
        self.states.clear()
        self.host._background('正在配对实验文件',lambda:dict(inventory=discover(folder,tables)))

    def scanned(self,inventory):
        self.blocks,self.issues = inventory
        for block in self.blocks:
            opts = self.settings['blocks'].get(block.key)
            if opts and opts.get('source_stamp') != self.stamp(block.video):
                opts['seeds_confirmed'] = False
        self.frame = self.active_key = None
        self.canvas.delete('all')
        self.list.delete(0,'end')
        self.selected.intersection_update(b.key for b in self.blocks)
        if len(self.blocks)==1:
            self.selected.add(self.blocks[0].key)
        self.refresh()
        if self.blocks:
            self.list.selection_set(0)
            self.preview()
        self.show_panel(True)
        self.summary.set(f'{len(self.blocks)} 个配对 · {len(self.issues)} 个待核对 · 已选 {len(self.selected)}')
        if self.issues:
            self.inventory()

    def choose_output(self):
        path = filedialog.askdirectory(parent=self)
        if path:
            self.output.set(path)

    def open_settings(self):
        path = filedialog.askopenfilename(parent=self,filetypes=[('JSON','*.json')])
        if path:
            try:
                data = read_json(Path(path))
                if not isinstance(data.get('blocks'),dict):
                    raise ValueError('缺少 Block 设置')
                for opts in data['blocks'].values():
                    if not isinstance(opts,dict) or not isinstance(opts.get('keyframes',{}),dict):
                        raise ValueError('标注设置格式无效')
                    for group in opts.get('keyframes',{}).values():
                        if len(group)>5 or any(len(pt)!=2 or not np.isfinite(pt).all() for pt in group):
                            raise ValueError('点位格式无效')
                    if 'led_roi' in opts and (len(opts['led_roi'])!=4 or not np.isfinite(opts['led_roi']).all()):
                        raise ValueError('LED 区域格式无效')
                for b in self.blocks:
                    opts = data['blocks'].get(b.key,data['blocks'].get(b.name,{}))
                    if opts.get('source_stamp') and opts['source_stamp'] != self.stamp(b.video):
                        opts['seeds_confirmed'] = False
                if not self.discard():
                    return
                self.dirty = False
                self.settings = data
                self.preview()
            except (OSError,ValueError,AttributeError,TypeError) as exc:
                messagebox.showerror('设置',str(exc),parent=self)

    def save_settings(self):
        path = filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('JSON','*.json')])
        if path:
            write_json(Path(path),self.settings)
            self.dirty = False
            return True

    def choose_intrinsics(self):
        path = filedialog.askopenfilename(parent=self,filetypes=[('JSON','*.json')])
        if path:
            self.dirty = True
            self.settings['intrinsics'] = path
            self.hint.set(f'相机内参 · {Path(path).name}')

    def calibrate(self):
        source = filedialog.askopenfilename(parent=self,filetypes=VIDEO_FILE_TYPES)
        if source:
            target = filedialog.asksaveasfilename(parent=self,defaultextension='.json',filetypes=[('JSON','*.json')])
            if target:
                self.host._background('计算相机内参',lambda:dict(calibrate_intrinsics_video(
                    source,target,cancel_event=self.host.cancel_event),experiment_intrinsics=target),cancellable=True)

    @staticmethod
    def stamp(video):
        stat = video.stat()
        return [str(video.resolve()),stat.st_size,stat.st_mtime_ns]

    def current(self):
        return self.settings['blocks'].setdefault(self.active_key,{})

    def preview(self):
        self.cancel_led()
        selected = self.list.curselection()
        if not selected:
            return
        block = self.blocks[self.list.index('active') if self.list.index('active') in selected else selected[0]]
        try:
            if block.key != self.active_key:
                self.frame_number.set(0)
            self.frame = indexed_frame(block.video,self.frame_number.get())
            self.displayed_frame = self.frame_number.get()
            self.active_key = block.key
            if block.name in self.settings['blocks'] and block.key not in self.settings['blocks']:
                self.settings['blocks'][block.key] = self.settings['blocks'].pop(block.name)
            self.checked.set(self.current().get('seeds_confirmed',False))
            self.before_s.set(self.current().get('before_s',DEFAULT_WINDOW_S))
            self.after_s.set(self.current().get('after_s',DEFAULT_WINDOW_S))
            self.refresh()
            self.draw()
        except (ValueError, OSError, cv2.error, tk.TclError) as exc:
            self.frame = self.active_key = None
            self.canvas.delete('all')
            self.hint.set(str(exc))

    def points(self):
        return self.current().setdefault('keyframes',{}).setdefault(str(self.displayed_frame),[])

    def draw(self):
        if self.frame is None:
            self.canvas.delete('empty_hint')
            if not self.canvas.find_all():
                self.canvas.create_text(self.canvas.winfo_width()/2,self.canvas.winfo_height()/2,
                    tags='empty_hint',fill='white',text='打开「文件与设置」选择实验目录，随后选择 Block 预览',
                    width=max(100,self.canvas.winfo_width()-32))
            return
        self.scale = _show(self.canvas,self.frame,self.zoom.get())
        settings = self.current()
        for i,(x,y) in enumerate(self.points()):
            x,y = x*self.scale,y*self.scale
            self.canvas.create_oval(x-4,y-4,x+4,y+4,outline=COLORS[i],width=2)
            self.canvas.create_text(x+8,y,anchor='w',text=LABELS[i],fill=COLORS[i])
        if 'led_roi' in settings:
            x,y,w,h = settings['led_roi']
            self.canvas.create_rectangle(*(t*self.scale for t in (x,y,x+w,y+h)),outline='#75ef91',width=2,tags='led_saved')
        n = len(self.points())
        self.hint.set(f'{self.active_key.split("/")[-1]} · 第 {self.displayed_frame} 帧 · '+(f'下一点 {LABELS[n]}' if n<5 else '五点已标记')+
                      f' · 平面标定帧 {settings.get("plane_frame",0)}')

    def location(self, event):
        h,w = self.frame.shape[:2]
        return (int(np.clip(self.canvas.canvasx(event.x)/self.scale,0,w-1)),
                int(np.clip(self.canvas.canvasy(event.y)/self.scale,0,h-1)))

    def click(self, event):
        if self.host.busy or self.frame is None:
            return
        x,y = self.canvas.canvasx(event.x),self.canvas.canvasy(event.y)
        h,w = self.frame.shape[:2]
        if not (0<=x<w*self.scale and 0<=y<h*self.scale):
            self.anchor = None
            return
        if self.mode.get() == '框选 LED':
            self.canvas.focus_set()
            self.anchor = self.location(event)
        elif len(self.points()) < 5:
            self.points().append(self.location(event))
            self.checked.set(False)
            self.confirm()
            self.draw()

    def cancel_led(self):
        self.anchor = None
        self.canvas.delete('led_preview')
        self.canvas.itemconfigure('led_saved',state='normal')

    def led_bounds(self,event):
        x,y = self.anchor
        u,v = self.location(event)
        return [min(x,u),min(y,v),abs(u-x),abs(v-y)]

    def drag_led(self,event):
        if self.anchor is None or self.frame is None or self.host.busy:
            return
        x,y,w,h = self.led_bounds(event)
        self.canvas.itemconfigure('led_saved',state='hidden')
        self.canvas.delete('led_preview')
        box = (x*self.scale,y*self.scale,(x+w)*self.scale,(y+h)*self.scale)
        for color,width in (('#132233',4),('#75ef91',2)):
            self.canvas.create_rectangle(*box,outline=color,width=width,tags='led_preview')
        label = self.canvas.create_text(box[0],box[1]-5,text=f'{w} × {h} px',
                                        anchor='sw',fill='white',tags='led_preview')
        left,top,right,bottom = self.canvas.bbox(label)
        dx = max(self.canvas.canvasx(0)+4-left,min(0,self.canvas.canvasx(self.canvas.winfo_width())-4-right))
        dy = max(0,self.canvas.canvasy(0)+4-top)
        self.canvas.move(label,dx,dy)
        bg = self.canvas.create_rectangle(left+dx-3,top+dy-2,right+dx+3,bottom+dy+2,
                                          fill='#132233',outline='',tags='led_preview')
        self.canvas.tag_raise(label,bg)

    def release(self,event):
        if self.anchor is None:
            return
        if not self.host.busy and self.frame is not None and self.mode.get() == '框选 LED':
            roi = self.led_bounds(event)
            if min(roi[2:])>3:
                self.dirty = True
                self.current()['led_roi'] = roi
                self.draw()
        self.cancel_led()

    def confirm(self):
        if self.active_key is not None:
            self.dirty = True
            groups = self.current().get('keyframes',{}).values()
            if not any(groups) or any(len(g)!=5 for g in groups if g):
                self.checked.set(False)
            self.current()['seeds_confirmed'] = self.checked.get()
            if self.checked.get():
                video = next(b.video for b in self.blocks if b.key==self.active_key)
                self.current()['source_stamp'] = self.stamp(video)

    def undo(self):
        if self.frame is not None and self.points():
            self.points().pop()
            self.checked.set(False)
            self.confirm()
            self.draw()

    def clear(self):
        if self.frame is not None:
            self.points().clear()
            self.checked.set(False)
            self.confirm()
            self.draw()

    def set_plane(self):
        if self.frame is not None:
            self.dirty = True
            self.current()['plane_frame'] = self.displayed_frame
            self.draw()

    def apply_window(self):
        try:
            before,after = self.before_s.get(),self.after_s.get()
            if not np.isfinite([before,after]).all() or min(before,after)<0:
                raise ValueError('窗口必须为非负秒数')
            if not self.selected:
                raise ValueError('请先勾选 Block')
            self.dirty = True
            for block in self.blocks:
                if block.key not in self.selected:
                    continue
                settings = self.settings['blocks'].setdefault(block.key,
                    self.settings['blocks'].pop(block.name,{}) if block.key not in self.settings['blocks'] else {})
                settings.update(before_s=before,after_s=after)
            self.summary.set(f'已应用至 {len(self.selected)} 个 Block · 首脉冲前 {before:g} s，末脉冲后 {after:g} s')
        except (ValueError,tk.TclError) as exc:
            self.hint.set(str(exc))

    def _refresh_tracking(self):
        """Only Tk consumes the latest frame. The worker never waits for display."""
        self.tracking_timer = None
        if not self.host.busy or not self.show_tracking.get():
            self.overlay.place_forget()
            self.tracking_frames.clear()
            self.overlay.delete('all')
            self.overlay.photo = None
        elif self.tracking_frames and self.canvas.winfo_ismapped():
            name, index, frame, raw, quality = self.tracking_frames.pop()
            if not self.overlay.winfo_manager():
                self.overlay.place(x=0, y=0, relwidth=1, relheight=1)
                self.overlay.update_idletasks()
            scale = _show(self.overlay, frame)
            for i in np.flatnonzero(quality):
                x, y = raw[i]*scale
                self.overlay.create_oval(x-6, y-6, x+6, y+6, outline=COLORS[i], width=2)
                label = LABELS[i] + ('?' if quality[i] == 2 else '')
                self.overlay.create_text(x+10, y, anchor='w', text=label, fill=COLORS[i])
            status = f'{name}  ·  第 {index} 帧  ·  可信 {np.count_nonzero(quality == 1)}/5'
            self.overlay.create_rectangle(0, 0, self.canvas.winfo_width(), 30, fill='#132233', outline='')
            self.overlay.create_text(12, 15, anchor='w', text=status, fill='white')
        if self.host.busy:
            self.tracking_timer = self.after(50, self._refresh_tracking)

    def run(self):
        if self.host.busy:
            return
        blocks = [b for b in self.blocks if b.key in self.selected]
        steps = tuple(stage for stage in STAGES if self.flags[stage].get())
        if not blocks or not steps or not self.output.get().strip():
            messagebox.showinfo('运行检查','请选择 Block、处理步骤及输出目录',parent=self)
            return
        output = Path(self.output.get()).resolve()
        if output==self.folder.resolve() or self.folder.resolve() in output.parents or output.is_file():
            messagebox.showerror('输出目录','请选择原始实验目录之外的文件夹',parent=self)
            return
        settings = json.loads(json.dumps(self.settings))
        for b in settings['blocks'].values():
            b['keyframes'] = {n:points for n,points in b.get('keyframes',{}).items() if points}
        self.job = (self.folder,output,settings,self.tables,steps)
        self.host._background('正在检查输入和缓存',lambda:dict(checks=preflight(
            blocks,settings,steps,output,self.host.cancel_event)),cancellable=True)

    def checked_job(self,checks):
        folder,output,_,_,steps = self.job
        dest = dataset_destination(output) if 'dataset' in steps else output
        lines = [f'{folder}\n输出到 {dest}', ' → '.join(FIELD_LABELS[k] for k in steps)]
        if output.exists() and any(output.iterdir()):
            lines.append('已有输出。新增运行报告，成功时更新所选 Block 的数据集。可返回选择新目录。')
        valid = {}
        for key,item in checks.items():
            why = item['errors']
            if not why:
                valid[key] = item['paths']
            text = ' · '.join(why+item['notes'])
            cached = '、'.join(FIELD_LABELS[k] for k in item['reuse']) or '无'
            lines.append(f'{key}    {"需处理" if why else "可运行"}\n{text}    复用 {cached}')
        actions = []
        if len(valid)<len(checks):
            actions.append(('补选所有步骤',lambda:[v.set(True) for v in self.flags.values()]))
        if valid:
            label = '仅运行可用项' if len(valid)<len(checks) else '开始处理'
            actions.append((f'{label} ({len(valid)})',lambda:self.execute(valid)))
        self.dialog('运行前检查',lines,actions)

    def execute(self,valid):
        folder,output,settings,tables,steps = self.job
        self.states = dict.fromkeys(valid,'等待')
        self.refresh()
        self.tracking_frames.clear()
        from .experiment_run import RunCancelled
        def process():
            try:
                return run_experiment(folder,output,settings,selected=set(valid),steps=steps,tables=tables,
                    progress=self.host._processing_progress,cancel_event=self.host.cancel_event,
                    marker_preview=lambda *sample:self.tracking_frames.append(sample),
                    expected=valid,on_stage=lambda k,s:self.host.events.put(('stage',(k,s))))
            except RunCancelled as exc:
                return exc.report
        self.host._background('处理实验',process,cancellable=True)
        if self.host.busy and 'video' in steps and self.tracking_timer is None:
            self._refresh_tracking()

    def stage(self,key,stage):
        self.states[key] = FIELD_LABELS.get(stage,{'complete':'完成','failed':'失败'}.get(stage,stage))
        self.refresh()
        self.summary.set(f'{key} · {self.states[key]}')

    def finished(self,report):
        grades = dict.fromkeys('ABC',0)
        gaps = 0
        reviews = 0
        for k in self.states:
            block = report['blocks'].get(k,{})
            self.states[k] = {'complete':'完成','failed':'失败','cancelled':'已取消'}.get(block.get('status'),'未运行')
            sync = block.get('sync',{})
            grade = sync.get('grade')
            dataset = block.get('dataset',{})
            if grade in grades:
                grades[grade] += 1
                gaps += len(sync.get('video_gaps',[]))
                reviews += len(set(dataset.get('sync_review_trials',[])) | set(dataset.get('motion_review_trials',[])))
                if grade == 'C':
                    self.states[k] = '同步失败'
                elif block.get('status') == 'complete':
                    review = grade == 'B' or sync.get('video_gaps') or dataset.get('needs_review')
                    self.states[k] = f'{grade} 完成' + ('·需复核' if review else '')
            if block.get('error'):
                self.host._log(f"{k} · {block['error']}")
        self.refresh()
        if sum(grades.values()):
            counts = '  '.join(f'{g} {n}' for g,n in grades.items())
            count = str(reviews) if any(b.get('dataset') for b in report['blocks'].values()) else '未计算'
            self.summary.set(f'同步 {counts} · 画面缺口 {gaps} · 时间待复核 Trial {count}')


class TrialPage(ttk.Frame):
    def __init__(self,parent,host):
        super().__init__(parent,padding=10)
        self.host = host
        self.dataset = self.data = self.capture = self.reader = self.undistorter = None
        self.tick = None
        self.position = 0
        self.raw_frame = None
        self.current_index = -2
        self.info = tk.StringVar(value='载入数据集并选择 Block。')
        self.coords = tk.StringVar()
        self.speed = tk.StringVar(value='1')
        bar = Flow(self)
        bar.pack(fill='x',pady=3)
        actions = ttk.Menubutton(bar,text='数据集')
        menu = tk.Menu(actions,tearoff=False)
        for title, action in [('打开数据集',self.browse),('导出 Trial',self.export_trial),
                              ('重新定位视频',self.relocate),('便携打包',self.package),
                              ('下一同步校正区间（橙色）',lambda:self.jump_quality('sync_corrected')),
                              ('下一画面缺口（紫色）',lambda:self.jump_quality('video_gap')),
                              ('下一时间待复核 Trial',self.next_review),
                              ('下一待复核帧',self.next_issue),('下一个脉冲',self.next_pulse)]:
            menu.add_command(label=title,command=action)
        actions.configure(menu=menu)

        def picker(label, width):
            group = ttk.Frame(bar)
            ttk.Label(group, text=label).pack(side='left', padx=(4, 5))
            field = ttk.Combobox(group, state='readonly', width=width, height=12)
            field.pack(side='left')
            return field

        self.subject_pick = picker('Subject', 13)
        self.block_pick = picker('Block', 17)
        self.trial_pick = picker('Trial', 12)
        self.subject_pick.bind('<<ComboboxSelected>>', lambda _: self.select_subject())
        for title, direction in (('上一 Trial',-1),('下一 Trial',1)):
            menu.add_command(label=title,command=lambda d=direction:self.jump_trial(d))
        menu.add_command(label='参数与坐标', command=self.details)
        controls = Flow(self)
        controls.pack(side='bottom',fill='x')
        ttk.Button(controls,text='播放/暂停',style='Accent.TButton',command=self.toggle)
        for title, amount in (('前一帧',-1),('后一帧',1)):
            ttk.Button(controls,text=title,command=lambda d=amount:self.step(d))
        ttk.Combobox(controls,textvariable=self.speed,values=('0.25','0.5','1','2'),state='readonly',width=4)
        review = ttk.Menubutton(controls, text='点位复核')
        review_menu = tk.Menu(review, tearoff=False)
        review.configure(menu=review_menu)
        for title, command in [('下一待复核帧', self.next_issue), ('修正当前帧反光点', self.edit_marker),
                               ('撤销本帧修正', self.undo_marker)]:
            review_menu.add_command(label=title, command=command)
        self.clock = tk.StringVar()
        ttk.Label(self,textvariable=self.clock,width=1,style='Section.TLabel').pack(fill='x')
        self.block_pick.bind('<<ComboboxSelected>>',lambda _:self.select_block())
        self.trial_pick.bind('<<ComboboxSelected>>',lambda _:self.load())
        self.parameter_line = ttk.Label(self,textvariable=self.info,width=1)
        self.parameter_line.pack(fill='x')
        workspace = ttk.Panedwindow(self,orient='horizontal')

        self.video = tk.Canvas(workspace,background='#132233',highlightthickness=0,width=3,height=1)
        self.skeleton = tk.Canvas(workspace,background='#122031',highlightthickness=0,width=2,height=1)
        workspace.add(self.video,weight=3)
        workspace.add(self.skeleton,weight=2)
        for canvas in (self.video,self.skeleton):
            canvas.bind('<Configure>',lambda _:self.paint())
        self.timeline = tk.Canvas(self,height=40,background='#e6edf5',highlightthickness=0)

        self.timeline.bind('<Button-1>',self.seek)
        self.slider = ttk.Scale(self,from_=0,to=1,command=self.slide)
        self.coordinate_line = ttk.Label(self,textvariable=self.coords,width=1)
        self.coordinate_line.pack(side='bottom',fill='x')
        self.slider.pack(side='bottom',fill='x')
        self.timeline.pack(side='bottom',fill='x')
        workspace.pack(fill='both',expand=True,pady=3)
        self.video.bind('<Double-Button-1>', lambda _: self.edit_marker())
        self.bind('<Unmap>',lambda _:self.pause())
        self.bind('<Configure>',self.fit_review)

    def fit_review(self,event):
        compact = event.height < 380 + 5*self.clock_height()
        if compact:
            self.parameter_line.pack_forget()
            self.coordinate_line.pack_forget()
        elif not self.coordinate_line.winfo_manager():
            self.parameter_line.pack(before=self.video.master,fill='x')
            self.coordinate_line.pack(before=self.slider,side='bottom',fill='x')

    def clock_height(self):
        return int(self.tk.call('font','metrics','TkDefaultFont','-linespace'))

    def pause(self):
        if self.tick is not None:
            self.toggle()

    def details(self):
        self.pause()
        items = []
        if self.data:
            sync = self.data['block'].get('sync') or {}
            trial = self.data['trial']
            for field,ids,label in [('correction_intervals','correction_ids','橙色 · 同步校正'),
                                    ('video_gaps','gap_ids','紫色 · 画面缺口')]:
                for item in sync.get(field,[]):
                    if trial and item['id'] not in trial.get(ids,[]):
                        continue
                    bounds = item['common_s']
                    stamp = '未映射' if not bounds else f'{bounds[0]:.4f}–{bounds[1]:.4f} s'
                    items.append(f"{label} {item['id']} · {stamp} · 帧 {item['frames']}")
        self.host.experiment_page.dialog('当前帧 · 参数与坐标',
            [self.info.get(),self.clock.get(),self.coords.get().replace('  ·  ','\n'),*items])

    def next_review(self):
        if self.dataset is None:
            return
        later = [i for i in self.review_ids if i > self.trial_pick.current()]
        if self.review_ids:
            self.trial_pick.current((later or self.review_ids)[0])
            self.load()
        else:
            self.clock.set('当前 Block 无时间待复核 Trial')

    def jump_quality(self, field):
        if self.data is None:
            return
        mask = self.data[field] == 1
        if len(mask):
            self.jump_to(mask & ~np.r_[False,mask[:-1]])

    def next_issue(self):
        if self.data is not None and self.data['mask'] is not None:
            if self.pending.any():
                self.jump_to(self.pending.any(axis=1))
            else:
                self.clock.set('当前范围无反光点待复核帧。时间校正和画面缺口请从「数据集」查看。')

    def next_pulse(self):
        if self.data is not None:
            self.jump_to(self.data['stim_pulse_count']>0)

    def jump_to(self,mask):
        self.pause()
        candidates = np.flatnonzero(mask)
        if len(candidates):
            later = candidates[candidates>self.position]
            self.slider.set(int(later[0] if len(later) else candidates[0]))
        else:
            self.clock.set('当前范围内没有对应帧')


    def browse(self):
        path = filedialog.askdirectory(parent=self)
        if path:
            try:
                self.open(path)
            except (ValueError,OSError) as exc:
                messagebox.showerror('数据集',str(exc),parent=self)

    def open(self,path,key=None):
        dataset = TrialDataset(path)
        rows = dataset.blocks()
        if not rows or (key and key not in [r['key'] for r in rows]):
            raise ValueError('数据集索引中找不到目标 Block')
        self.dataset, self.all_rows = dataset, rows
        subjects = list(dict.fromkeys(r['subject'] for r in rows))
        self.subject_pick['values'] = subjects
        target = next((r for r in rows if r['key'] == key), rows[0])
        self.subject_pick.current(subjects.index(target['subject']))
        self.select_subject(target['key'])

    def select_subject(self, key=None):
        self.rows = [r for r in self.all_rows if r['subject'] == self.subject_pick.get()]
        multiple = len({r['session'] for r in self.rows}) > 1
        labels = [f"{r['session']} / {r['name'].split('_')[-1]}" if multiple else r['name']
                  for r in self.rows]
        if len(set(labels)) < len(labels):
            labels = [f"{r['session']} / {r['name']}" for r in self.rows]
        self.block_pick['values'] = labels
        self.block_pick.current(next((i for i, r in enumerate(self.rows) if r['key'] == key), 0))
        self.select_block()

    def export_trial(self):
        if self.dataset is None or self.trial_pick.current() <= 0:
            self.info.set('请先选择一个 Trial')
            return
        dataset,key,trial = self.dataset,self.key,self.ids[self.trial_pick.current()]
        target = filedialog.asksaveasfilename(parent=self,title='导出 Trial 时间表',
                                              initialfile=f'{self.rows[self.block_pick.current()]["name"]}_{trial}.csv',
                                              defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if target:
            self.host._background('导出 Trial 时间表',lambda:dict(status='trial_export_complete',
                                  path=str(dataset.export_trial(key,trial,target))))

    def select_block(self):
        self.key = self.rows[self.block_pick.current()]['key']
        rows = self.dataset.trials(self.key)
        self.ids = [None]+[row['id'] for row in rows]
        self.review_ids = []
        labels = ['完整 Block']
        for i,row in enumerate(rows,1):
            meta = json.loads(row['metadata'])
            reason = (' 校正' if meta.get('sync_review_required') else '') + (' 缺口' if meta.get('motion_review_required') else '')
            if reason:
                self.review_ids.append(i)
            labels.append(row['id']+reason)
        self.trial_pick['values'] = labels
        self.trial_pick.current(0)
        self.load()

    def jump_trial(self,direction):
        if self.dataset and self.trial_pick.current() >= 0:
            self.trial_pick.current(int(np.clip(self.trial_pick.current()+direction,0,len(self.ids)-1)))
            self.load()

    def load(self):
        self.shutdown()
        self.position = 0
        self.clock.set('')
        self.coords.set('')
        for canvas in (self.video,self.skeleton,self.timeline):
            canvas.delete('all')
        self.raw_frame = self.data = None
        self.current_index = -2
        self.undistorter = None
        try:
            self.data = self.dataset.load(self.key,self.ids[self.trial_pick.current()])
            try:
                video = self.dataset.verified_video_path(self.data['block'])
            except (OSError,ValueError) as exc:
                self.host._log(f'视频需重新定位 · {exc}')
            else:
                self.capture = cv2.VideoCapture(str(video))
                if self.capture.isOpened():
                    self.reader = TimedFrameReader(self.capture)
            intrinsics = self.data['assets']/'intrinsics.json'
            if self.data['block'].get('coordinate_system') == 'undistorted_full_frame' and not intrinsics.is_file():
                self.shutdown()
                raise ValueError('回看缺少相机内参，无法在原画面上定位去畸变坐标')
            if self.capture is not None and self.capture.isOpened() and intrinsics.is_file():
                self.undistorter = Undistorter(intrinsics,(int(self.capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                                                          int(self.capture.get(cv2.CAP_PROP_FRAME_HEIGHT))))
            self.slider.configure(to=max(1,len(self.data['indices'])-1))
            self.prepare_view()
            self.slider.set(0)
            self.render(0)
        except (ValueError,OSError,KeyError,cv2.error) as exc:
            self.shutdown()
            self.data = None
            self.info.set(str(exc))

    def prepare_view(self):
        data = self.data
        mask = data['mask']
        self.pending = None if mask is None else ~mask & ~np.asarray(data.get('manual', False))
        self.pending_frames = np.flatnonzero(self.pending.any(axis=1)) if mask is not None else []
        body = data['body']
        if body is not None and np.isfinite(body).any():
            points = body[np.isfinite(body).all(axis=2)]
            lo,hi = points.min(axis=0),points.max(axis=0)
            self.center = (lo+hi)/2
            self.span = max(1,float(max(hi-lo)))

    def commit_marker(self, joint=None, point=None):
        if self.host.busy:
            raise ValueError('请等待后台任务完成')
        save_point(self.dataset, self.data, self.position, joint, point)
        self.data = self.dataset.load(self.key, self.ids[self.trial_pick.current()])
        self.prepare_view()
        self.render(self.position)

    def undo_marker(self):
        self.pause()
        if self.data is None or not len(self.data['indices']):
            return
        try:
            self.commit_marker()
        except (ValueError, OSError, KeyError, cv2.error) as exc:
            messagebox.showerror('撤销本帧修正', str(exc), parent=self)

    def edit_marker(self):
        self.pause()
        if self.host.busy:
            self.clock.set('请等待后台任务完成')
        elif self.raw_frame is None or self.data is None or self.data['mask'] is None:
            self.clock.set('请先载入包含五点轨迹和原视频的 Block')
        else:
            MarkerEditor(self)

    def slide(self,value):
        if self.data is not None:
            self.render(int(round(float(value))))

    def render(self,position):
        data = self.data
        if data is None:
            return
        trial = data['trial']
        sync = data['block'].get('sync') or {}
        prefix = self.key + ' · 同步 '+sync.get('grade','未分级')
        if trial:
            p = trial.get('parameters') or {}
            prefix += (f" · {trial['trial']} · {trial['current_ma']} mA · {trial['frequency_hz'] or '—'} Hz"
                       f" · {len(trial['pulses'])} 脉冲")
            for field, label, unit in (('pulse_width_ms','波宽',' ms'), ('pulse_gap_ms','波间隔',' ms'),
                                       ('channel','触点',''), ('mode','模式','')):
                if p.get(field) not in (None, '', '/'):
                    prefix += f' · {label} {p[field]}{unit}'
            direction = DIRECTION_LABELS.get(p.get('response_direction'))
            if direction:
                prefix += f' · 人工记录 {direction}'
            if trial.get('motion_review_required'):
                prefix += ' · 画面缺口'
            if trial.get('motion_review_required') or trial['truncated'] or not trial['eligible']:
                prefix += ' · 待复核'
            if trial['issues']:
                prefix += ' · ' + '、'.join(trial['issues'])
        if not len(data['indices']):
            self.info.set(prefix+' · 无对齐画面')
            self.video.delete('all')
            self.skeleton.delete('all')
            self.timeline.delete('all')
            self.coords.set('')
            return
        self.position = position = min(max(0,position),len(data['indices'])-1)
        index = int(data['indices'][position])
        if index != self.current_index and self.reader is not None:
            frame = self.reader.read(index, data['frames']['time_s'][position])
            self.raw_frame = self.undistorter.apply(frame) if self.undistorter and frame is not None else frame
            self.current_index = index
        time_s = data['relative_s'][position]
        text = f'{time_s:+.3f} s' if np.isfinite(time_s) else '公共时间未映射'
        common = data['common'][position]
        stamp = f'{common:.3f} s' if np.isfinite(common) else '未映射'
        self.clock.set(f'第 {index} 帧   ·   公共时间 {stamp}' + (f'   ·   首刺激 {text}' if trial else ''))
        notes = []
        if self.pending is not None and self.pending[position].any():
            notes.append('反光点待复核 · '+'、'.join(LABELS[j] for j in np.flatnonzero(self.pending[position])))
        if 'manual' in data and data['manual'][position].any():
            notes.append('已手动修正')
        for field, label in [('sync_corrected','橙色·同步校正'),('video_gap','紫色·画面缺口')]:
            if field in data and data[field][position] == 1:
                notes.append(label)
        if notes:
            self.clock.set(self.clock.get()+' · '+' / '.join(notes))
        self.info.set(prefix)
        self.paint()

    def paint(self):
        if self.data is None or not len(self.data['indices']):
            return
        data,i = self.data,self.position
        self.skeleton.delete('all')
        self.timeline.delete('all')
        self.video.delete('all')
        if self.raw_frame is not None:
            scale = _show(self.video,self.raw_frame)
        else:
            warning = '未找到匹配时间戳的画面' if self.reader is not None else '视频不可用，可重新定位'
            self.video.create_text(15,25,anchor='w',text=warning,fill='white')
        coords = data.get('mm' if data['block']['metric'] else 'pixel')
        units = 'mm' if data['block']['metric'] else 'px'
        ttl = f"LED {data['led'][i]} / BL TTL {data['bl_state'][i]}"
        if 'stim_pulse_count' in data:
            count = data['stim_pulse_count'][i]
            ttl += f" · 帧区间脉冲 {count if count >= 0 else '—'}"
        if coords is not None:
            self.skeleton.create_text(15,18,anchor='w',text=f'髂嵴参考 · {units}',fill='white')
            labels = []
            for n,(x,y) in enumerate(coords[i]):
                if self.raw_frame is not None and np.isfinite(data['pixel'][i,n]).all():
                    u,v = data['pixel'][i,n]*scale
                    self.video.create_oval(u-4,v-4,u+4,v+4,outline=COLORS[n],width=2)
                    self.video.create_text(u+8,v,anchor='w',fill=COLORS[n],text=LABELS[n]+('?' if not data['mask'][i,n] else ''))
                labels.append(f'{LABELS[n]} {x:.1f}, {y:.1f}' if np.isfinite(x+y) else LABELS[n]+' —')
            self.coords.set('  ·  '.join(labels)+f" ({units}) · {ttl}")
            points = data['body'][i]
            if not data['mask'][i,0]:
                self.skeleton.create_text(15,48,anchor='w',text='髂嵴参考不可用',fill='white')
            if np.isfinite(points).any():
                w,h = self.skeleton.winfo_width(),self.skeleton.winfo_height()
                pixels = (points-self.center)*(.76*min(w,h)/self.span)+[w/2,h/2]
                for a,b in zip(pixels,pixels[1:]):
                    if np.isfinite([a,b]).all():
                        self.skeleton.create_line(*a,*b,fill='#a4bbc9',width=3)
                for n,(u,v) in enumerate(pixels):
                    if np.isfinite(u+v):
                        self.skeleton.create_oval(u-4,v-4,u+4,v+4,fill=COLORS[n],outline='')
        else:
            self.coords.set(f"{ttl} · 无五点轨迹")
        w = self.timeline.winfo_width()
        times = data['relative_s']
        if len(times)>1:
            for field,color in [('sync_corrected','#ffb555'),('video_gap','#9550ca')]:
                if field not in data:
                    continue
                changes = np.diff(np.r_[0, data[field]==1, 0])
                for start,end in zip(np.flatnonzero(changes==1),np.flatnonzero(changes==-1)):
                    left = w*start/(len(times)-1)
                    self.timeline.create_rectangle(left,0,max(left+3,w*end/(len(times)-1)),40,
                                                   fill=color,outline='')
            if len(self.pending_frames):
                for pos in np.unique((w*self.pending_frames/(len(times)-1)).astype(int)):
                    self.timeline.create_line(pos, 0, pos, 9, fill='#b37a0a', width=2)
            for pos in np.unique((w*np.flatnonzero(data['stim_pulse_count']>0)/(len(times)-1)).astype(int)):
                self.timeline.create_line(pos,0,pos,40,fill='#c04444',width=2)
        x = w*i/max(1,len(times)-1)
        self.timeline.create_line(x,0,x,40,fill='#2563eb',width=2)

    def seek(self,event):
        if self.data is not None:
            self.slider.set(round(event.x/max(1,self.timeline.winfo_width())*(len(self.data['indices'])-1)))

    def step(self,direction):
        if self.data is not None:
            self.slider.set(int(np.clip(self.position+direction,0,max(0,len(self.data['indices'])-1))))

    def toggle(self):
        if self.tick is not None:
            self.after_cancel(self.tick)
            self.tick = None
        elif self.data is not None:
            self.play_due = monotonic()
            self._schedule_advance()

    def _schedule_advance(self):
        pts = self.data['frames']['time_s']
        if self.position+1 < len(pts):
            dt = pts[self.position+1]-pts[self.position]
            # Rendering is part of the frame interval, not an extra delay.
            self.play_due += dt/float(self.speed.get())
            self.tick = self.after(max(1,round(1000*(self.play_due-monotonic()))),self.advance)

    def advance(self):
        self.tick = None
        pts = self.data['frames']['time_s']
        first = self.position+1
        if first >= len(pts):
            return
        # If the display is late, render the latest due picture and its own
        # coordinates together. Manual stepping still visits every saved frame.
        speed = float(self.speed.get())
        due_pts = pts[first] + max(0, monotonic()-self.play_due)*speed
        target = int(np.searchsorted(pts, due_pts, side='right'))-1
        self.play_due += (pts[target]-pts[first])/speed
        self.step(target-self.position)
        self._schedule_advance()

    def relocate(self):
        if self.dataset is None:
            return
        path = filedialog.askopenfilename(parent=self,filetypes=VIDEO_FILE_TYPES)
        if path:
            try:
                self.dataset.relocate(self.key,path)
                self.load()
            except (ValueError,OSError) as exc:
                messagebox.showerror('重新定位',str(exc),parent=self)

    def package(self):
        if self.dataset is None:
            return
        parent = filedialog.askdirectory(parent=self)
        if parent:
            dataset = self.dataset
            target = Path(parent)/(dataset.root.name+'_portable')
            self.host._background('打包实验数据集',lambda:dataset.package(target,
                progress=self.host._processing_progress,cancel_event=self.host.cancel_event),cancellable=True)

    def shutdown(self):
        if self.tick is not None:
            self.after_cancel(self.tick)
            self.tick = None
        if self.capture is not None:
            self.capture.release()
            self.capture = None
            self.reader = None


class MarkerEditor(tk.Toplevel):
    """Edit a single observation in the same pixel space as playback."""
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.transient(page.winfo_toplevel())
        self.title(f'修正反光点 · 第 {page.current_index} 帧')
        self.geometry(f'{min(1080, self.winfo_screenwidth()*9//10)}x{min(800, self.winfo_screenheight()*8//10)}')
        bar = Flow(self)
        bar.pack(fill='x', padx=8, pady=6)
        self.joint = ttk.Combobox(bar, values=LABELS, state='readonly', width=10)
        pending = np.flatnonzero(page.pending[page.position])
        self.joint.current(int(pending[0]) if len(pending) else 0)
        self.joint.bind('<<ComboboxSelected>>', self.reset)
        ttk.Button(bar, text='标为缺失', command=self.missing)
        ttk.Button(bar, text='保存本点', style='Accent.TButton', command=self.save)
        ttk.Button(bar, text='取消', command=self.destroy)
        self.note = tk.StringVar()
        ttk.Label(self, textvariable=self.note, wraplength=self.winfo_screenwidth()*8//10).pack(anchor='w', padx=10)
        self.canvas = tk.Canvas(self, background='#132233', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True, padx=8, pady=8)
        self.canvas.bind('<Configure>', self.draw)
        self.canvas.bind('<Button-1>', self.click)
        self.bind('<Escape>', lambda _: self.destroy())
        self.scale = 0
        self.reset()
        self.grab_set()

    def reset(self, event=None):
        xy = self.page.data['pixel'][self.page.position, self.joint.current()]
        self.point = xy if np.isfinite(xy).all() else None
        self.draw()

    def missing(self):
        self.point = None
        self.draw()

    def click(self, event):
        if not self.scale:
            return
        h, w = self.page.raw_frame.shape[:2]
        x, y = event.x/self.scale, event.y/self.scale
        if 0 <= x < w and 0 <= y < h:
            self.point = (x, y)
            self.draw()

    def draw(self, event=None):
        if self.canvas.winfo_width() <= 1:
            return
        self.scale = _show(self.canvas, self.page.raw_frame)
        status = '缺失' if self.point is None else '%.1f, %.1f px' % tuple(self.point)
        self.note.set(f'{self.joint.get()} · {status}    单击球心重新定位，或直接保存以确认当前位置。仅修改本帧。')
        for j, xy in enumerate(self.page.data['pixel'][self.page.position]):
            active = j == self.joint.current()
            point = self.point if active else xy
            if point is None or not np.isfinite(point).all():
                continue
            x, y = np.asarray(point)*self.scale
            radius = 11 if active else 5
            self.canvas.create_oval(x-radius,y-radius,x+radius,y+radius,outline=COLORS[j],width=2)
            self.canvas.create_text(x+radius+3,y,text=LABELS[j],anchor='w',fill=COLORS[j])

    def save(self):
        try:
            self.page.commit_marker(self.joint.current(), self.point)
        except (ValueError, OSError, KeyError, cv2.error) as exc:
            messagebox.showerror('保存反光点', str(exc), parent=self)
            return
        self.destroy()
