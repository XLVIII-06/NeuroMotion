import unittest
from neuromotion.gui import NeuroMotionApp


class LayoutTest(unittest.TestCase):
    def test_workspace(self):
        for factor in (1,1.25,1.5,2):
            with self.subTest(scale=factor):
                self.check_scale(factor)

    def check_scale(self, factor):
        import tkinter as tk
        from unittest.mock import patch
        init = tk.Tk.__init__
        def scaled(root):
            init(root)
            root.tk.call('tk','scaling',factor*96/72)
        with patch.object(tk.Tk,'__init__',scaled):
            app = NeuroMotionApp()
        app.attributes('-alpha', 0)
        self.addCleanup(app._close)
        errors = []
        app.report_callback_exception = lambda *args: errors.append(str(args))
        app.update()
        tabs = app.navigation.tabs()[:4]
        self.assertEqual([app.navigation.tab(t,'text') for t in tabs],['数据预处理','数据集回看','相机录制','设置'])
        self.assertEqual(app.navigation.select(),tabs[0])
        def geometry():
            return (app.nametowidget(app.navigation.select()).winfo_y(),
                    [app.navigation.identify(x,15) for x in range(app.navigation.winfo_width())])
        initial = geometry()
        for tab in tabs:
            app.navigation.select(tab)
            app.update()
            self.assertEqual(initial,geometry())
        for size in ('1200x900', '1366x690', '680x520'):
            app.navigation.select(app.experiment_page)
            app.geometry(size)
            app.update()
            page = app.experiment_page
            page.show_panel(True)
            app.update()
            for widget in (app.cancel_button, page.primary):
                self.assertTrue(widget.winfo_ismapped())
                self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
            batch = next(w for w in page.sidebar.content.winfo_children()
                         if [c.cget('text') for c in w.winfo_children() if c.winfo_class()=='TButton']
                         == ['全选','取消全选','选择失败项'])
            widths = [c.winfo_width() for c in batch.winfo_children()]
            self.assertLessEqual(max(widths)-min(widths),1)
            self.assertEqual(page.sidebar.canvas.xview(),(0.,1.))
            if factor == 1 and not page.compact:
                self.assertLess(page.rail.winfo_width(),275)
            if page.compact:
                page.toggle_panel()
                app.update()
            widgets = page.annotation_bar.winfo_children()
            spin = next(c for c in widgets if c.winfo_class()=='TSpinbox')
            self.assertEqual(spin.winfo_height(),spin.winfo_reqheight())
            row_height = max(c.winfo_height() for c in widgets)
            self.assertLessEqual(abs(2*spin.winfo_y()+spin.winfo_height()-row_height),1)
            self.assertGreater(page.canvas.winfo_height(),60)

            app.navigation.select(app.trial_page)
            app.update()
            self.assertGreater(app.trial_page.video.winfo_height(), 80)
            self.assertGreater(app.trial_page.skeleton.winfo_width(), 80)
            self.assertTrue(app.trial_page.slider.winfo_ismapped())
            self.assertFalse(errors, errors)
        self.doCleanups()


    def test_preview_does_not_select_or_change_batch(self):
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        from neuromotion.experiment import Block

        app = NeuroMotionApp()
        app.attributes('-alpha', 0)
        self.addCleanup(app._close)
        self.addCleanup(setattr, app.experiment_page, 'dirty', False)
        page = app.experiment_page
        app.navigation.select(page)
        app.update()
        path = Path(__file__)
        blocks = [Block('S','1',name,path,path,path,[]) for name in ('B00','B01')]
        with patch('neuromotion.experiment_ui.indexed_frame', return_value=np.zeros((60,80,3), dtype='uint8')):
            page.scanned((blocks,[]))
            app.update()
            def click(index):
                x,y,w,h = page.list.bbox(index)
                for event in ('<ButtonPress-1>','<ButtonRelease-1>'):
                    page.list.event_generate(event,x=x+2,y=y+h//2)
                app.update()
            click(0)
            self.assertEqual(page.selected,{blocks[0].key})
            click(0)
            self.assertFalse(page.selected)
            click(0)
            page.list.selection_clear(0,'end')
            page.list.selection_set(1)
            page.preview()
            self.assertEqual(page.active_key,blocks[1].key)
            self.assertEqual(page.selected,{blocks[0].key})
            click(1)
            self.assertEqual(len(page.selected),2)
            self.assertEqual(page.after_s.get(),1)
            page.mode.set('框选 LED')
            canvas = page.canvas
            canvas.event_generate('<ButtonPress-1>',x=140,y=120)
            canvas.event_generate('<B1-Motion>',x=40,y=30)
            app.update()
            self.assertTrue(canvas.find_withtag('led_preview'))
            self.assertNotIn('led_roi',page.current())
            box = canvas.coords(canvas.find_withtag('led_preview')[0])
            self.assertLess(box[0],box[2])
            canvas.event_generate('<ButtonRelease-1>',x=40,y=30)
            self.assertFalse(canvas.find_withtag('led_preview'))
            saved = page.current()['led_roi']
            page.dirty = False
            self.assertEqual(canvas.coords('led_saved'),box)
            canvas.event_generate('<ButtonPress-1>',x=65,y=70)
            canvas.event_generate('<B1-Motion>',x=110,y=140)
            page.cancel_led()
            canvas.event_generate('<ButtonRelease-1>',x=110,y=140)
            self.assertEqual(page.current()['led_roi'],saved)
            page.after_s.set(3)
            page.apply_window()
            page.dirty = False
            self.assertEqual([page.settings['blocks'][b.key]['after_s'] for b in blocks],[3,3])
            self.assertNotIn('led_roi',page.settings['blocks'][blocks[0].key])
            page.lock(True)
            page.stage(blocks[0].key,'video')
            self.assertEqual(page.active_key,blocks[1].key)
            page.lock(False)
            page.states = {blocks[0].key:'完成',blocks[1].key:'失败'}
            page.failures()
            self.assertEqual(page.selected,{blocks[1].key})
