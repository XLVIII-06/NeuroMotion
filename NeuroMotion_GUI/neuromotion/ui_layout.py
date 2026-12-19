import tkinter as tk
from tkinter import ttk


class Navigation(ttk.Notebook):
    '''Use compact native menus when the tab labels no longer fit.'''
    def __init__(self, parent, label):
        style = ttk.Style(parent)
        style.layout('Compact.TNotebook.Tab', [])
        super().__init__(parent)
        self.selector = ttk.Menubutton(parent, text=label)
        self.menu = tk.Menu(self.selector, tearoff=False)
        self.selector.configure(menu=self.menu)
        self.label = label
        self.bind('<Configure>', self.refresh)
        self.bind('<<NotebookTabChanged>>', self.refresh)

    def refresh(self, event=None):
        tabs = [t for t in self.tabs() if self.tab(t, 'state') != 'hidden']
        if not tabs or self.select() not in tabs:
            return
        # The native notebook's tab requests depend on the current theme.
        from tkinter import font
        face = font.Font(root=self, font=ttk.Style(self).lookup('TNotebook.Tab','font'))
        compact = sum(face.measure(self.tab(t,'text')) + 42 for t in tabs) > self.winfo_width()
        if compact:
            self.menu.delete(0, 'end')
            for page in tabs:
                self.menu.add_command(label=self.tab(page,'text'), command=lambda p=page:self.select(p))
            self.selector.configure(text=self.label+'   /   '+self.tab(self.select(),'text'))
            if not self.selector.winfo_manager():
                self.selector.pack(before=self, fill='x')
                self.configure(style='Compact.TNotebook')
        elif self.selector.winfo_manager():
            self.selector.pack_forget()
            self.configure(style='TNotebook')


class Flow(ttk.Frame):
    '''Wrap a stable row of actions by their real requested sizes.'''
    def __init__(self, parent):
        super().__init__(parent)
        self.bind('<Configure>', self.arrange)
        self.bind('<Map>', self.arrange)

    def arrange(self, event=None):
        width = self.winfo_width()
        children = self.winfo_children()
        h = max((child.winfo_reqheight() for child in children), default=1)
        x = y = height = 0
        for child in children:
            w = child.winfo_reqwidth()
            if x and x+w > width:
                y += height+3
                x = height = 0
            # A stretched native spinbox leaves an unpainted strip below its field.
            field_h = child.winfo_reqheight() if isinstance(child, ttk.Spinbox) else h
            child.place(x=x, y=y+(h-field_h)//2, width=min(w,width), height=field_h)
            x += w+4
            height = max(height,h)
        if self.winfo_reqheight() != y+height:
            self.configure(height=y+height)


class Scroller(ttk.Frame):
    def __init__(self, parent, width=240, height=100, padding=4):
        super().__init__(parent)
        c = self.canvas = tk.Canvas(self, width=width, height=height, highlightthickness=0,
                                    background='#F4F7FA')
        bar = ttk.Scrollbar(self, command=c.yview)
        bar.pack(side='right', fill='y')
        horizontal = ttk.Scrollbar(self, orient='horizontal', command=c.xview)
        c.configure(yscrollcommand=bar.set, xscrollcommand=horizontal.set)
        c.pack(fill='both', expand=True)
        self.content = ttk.Frame(c, padding=padding)
        window = c.create_window(0,0,window=self.content,anchor='nw')

        def resize(event):
            needed = self.content.winfo_reqwidth()
            c.itemconfigure(window, width=max(needed,c.winfo_width()))
            c.configure(scrollregion=c.bbox('all'))
            if needed > c.winfo_width():
                if not horizontal.winfo_manager():
                    horizontal.pack(before=c, side='bottom', fill='x')
            else:
                horizontal.pack_forget()
                c.xview_moveto(0)
        c.bind('<Configure>',resize)
        self.content.bind('<Configure>',resize)
        def reveal(event):
            target = event.widget
            if not str(target).startswith(str(self.content)+'.'):
                return
            for axis in ('x','y'):
                size = 'width' if axis=='x' else 'height'
                viewport = getattr(c,'winfo_'+size)()
                total = max(1,getattr(self.content,'winfo_'+size)())
                offset = getattr(target,'winfo_root'+axis)()-getattr(c,'winfo_root'+axis)()
                overflow = offset+getattr(target,'winfo_'+size)()-viewport
                delta = offset if offset<0 else max(0,overflow)
                if delta:
                    move = getattr(c,axis+'view')
                    move('moveto',move()[0]+delta/total)
        self.winfo_toplevel().bind('<FocusIn>', reveal, add='+')
