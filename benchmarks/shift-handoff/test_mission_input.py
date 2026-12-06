"""仅在离屏 SVG-Edit 本地跑真实输入与下载；用 python -m unittest test_mission_input。"""
import json,tempfile,unittest
from pathlib import Path
from xml.etree import ElementTree as ET
from mission_mcp import Mission
class InputTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.m=Mission(self.root);self.addCleanup(self.m.close)
        self.m.call('map_view',{})
        self.call('map_file',action='open_copy')
    def call(self,name,**args):return self.m.call(name,{'frame':self.m.frame,**args})
    def click(self,x,y,double=False):
        self.call('map_input',action='double' if double else 'click',start=[x,y])
    def key(self,key):self.call('map_input',action='key',key=key)
    def replace(self,value):
        self.key('Control+a')
        self.call('map_input',action='type',text=value)
    def save(self):
        self.call('map_file',action='submit_review',filename='test-review.svg')
        return ET.parse(self.root/'files/test-review.svg')
    def test_plain_text_saved(self):
        self.click(362,550);self.click(362,590,double=True)
        self.replace('CHECK-IN / SOUTH LOBBY 南')
        self.assertEqual(self.save().find(".//*[@id='footer']").text,'CHECK-IN / SOUTH LOBBY 南')
    def test_color_field_saved(self):
        self.click(300,310);self.click(172,701);self.click(520,671)
        self.replace('ffffff');self.click(623,440)
        self.assertIn(self.save().find(".//*[@id='west']").get('fill').lower(),('#ffffff','#fff'))
    def test_numeric_field_saved(self):
        self.click(342,405);self.click(470,60);self.replace('505')
        self.key('Enter');self.click(915,646)
        desk=self.save().find(".//*[@id='desk']")
        self.assertEqual((desk.get('cx'),desk.get('cy')),('505','208'))
    def test_source_and_unfocused_denied(self):
        with self.assertRaisesRegex(ValueError,'keyboard focus'):self.call('map_input',action='type',text='test')
        tool=self.m.p.locator('#tool_source')
        r=tool.bounding_box()
        with self.assertRaisesRegex(ValueError,'Source view'):
            self.click(round(r['x']+r['width']/2),round(r['y']+r['height']/2))
        # 主持人从编辑器原生按钮打开源码，验证纵深防护不会将其识别为合法文字编辑。
        tool.click();source=self.m.p.locator('#svg_source_textarea')
        source.click();before=source.input_value()
        with self.assertRaisesRegex(ValueError,'Source view'):self.call('map_input',action='type',text='test')
        self.assertEqual(source.input_value(),before)
    def test_stale_frame_never_sends_input_or_save(self):
        stale=self.m.frame
        self.m.call('map_view',{})
        for name,args in [('map_input',dict(action='drag',start=[342,405],end=[717,405])),('map_file',dict(action='submit_review',filename='stale.svg'))]:
            with self.assertRaisesRegex(ValueError,'Stale frame'):self.m.call(name,{'frame':stale,**args})
        self.assertFalse((self.root/'files/stale.svg').exists())
        self.assertEqual(self.save().find(".//*[@id='desk']").get('cx'),'130')
class VersionTests(unittest.TestCase):
    def test_historical_run_is_left_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);state=path/'state.json';state.write_text('{"stage":"review"}',encoding='utf8')
            before=state.read_bytes()
            with self.assertRaisesRegex(ValueError,'protocol version'):Mission(path)
            self.assertEqual(state.read_bytes(),before)
            self.assertEqual(list(path.iterdir()),[state])
if __name__=='__main__':unittest.main()

