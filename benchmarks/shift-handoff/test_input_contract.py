"""验证非法输入在发事件、改文件、发卡和锁定交班之前拒绝。"""
import asyncio,base64,json,re,sys,tempfile,unittest
from pathlib import Path
from mcp import ClientSession
from mcp.client.stdio import stdio_client,StdioServerParameters
from mission_mcp import Mission
from fixture import DATA,HERE
class ContractTests(unittest.TestCase):
    def test_invalid_inputs_do_not_start_session(self):
        invalid=[
            ('other_tool',{},'Unknown tool'),
            ('map_view',{'view':'future'},'Unsupported view'),
            ('map_view',{'user':'extra'},'Invalid arguments'),
            ('map_file',{'frame':'f','action':'print_file','filename':'x.svg'},'Unsupported action'),
            ('map_file',{'frame':'f','action':'reopen'},'Missing filename'),
            ('map_file',{'frame':'f','action':'submit_review'},'Missing filename'),
            ('map_file',{'frame':'f','action':'publish'},'Missing filename'),
            ('map_input',{'frame':'f','action':'triple','start':[5,5]},'Unsupported action'),
            ('map_input',{'frame':'f','action':'click'},'Missing start'),
            ('map_input',{'frame':'f','action':'double'},'Missing start'),
            ('map_input',{'frame':'f','action':'drag','start':[5,5]},'Missing end'),
            ('map_input',{'frame':'f','action':'key'},'Missing key'),
            ('map_input',{'frame':'f','action':'key','key':'Control+o'},'Unsupported key'),
            ('map_input',{'frame':'f','action':'type'},'Missing text'),
            ('map_input',{'frame':'f','action':'click','start':['5','5']},'must be integer'),
            ('map_handoff',{'frame':'f','filename':'x.svg','room':'East Hall','desk':'South Lobby','printed_line':'x'},'Missing note'),
            ('map_handoff',{'frame':'f','filename':'x.svg','room':'East Hall','desk':'South Lobby','printed_line':'x','note':'n','force':True},'Invalid arguments')]
        with tempfile.TemporaryDirectory() as tmp:
            m=Mission(Path(tmp))
            for name,args,reason in invalid:
                with self.subTest(name=name,args=args):
                    with self.assertRaisesRegex(ValueError,reason):m.call(name,args)
                    self.assertFalse(m.started)
                    self.assertIsNone(m.p);self.assertEqual(m.frame,'');self.assertFalse(m.manifest.exists())
                    self.assertEqual(list((m.d/'screens').iterdir()),[]);self.assertEqual(list((m.d/'versions').iterdir()),[])
    def test_stdio_rejects_and_accepts_next_valid_call(self):
        async def exercise(folder):
            args=StdioServerParameters(command=sys.executable,args=['-B',str(HERE/'mission_mcp.py'),str(folder)])
            async with stdio_client(args) as pipes:
                async with ClientSession(*pipes) as client:
                    await client.initialize()
                    wrong=await client.call_tool('map_view',{'view':'future'})
                    self.assertTrue(wrong.is_error);self.assertTrue(all(x.type=='text' for x in wrong.content))
                    initial=await client.call_tool('map_view',{})
                    self.assertFalse(initial.is_error);self.assertEqual(base64.b64decode(initial.content[1].data),(DATA/'shift-brief.png').read_bytes())
                    frame=re.search(r'frame=([0-9a-f]+)',initial.content[0].text)[1]
                    opened=await client.call_tool('map_file',{'frame':frame,'action':'open_copy'})
                    self.assertFalse(opened.is_error)
                    frame=re.search(r'frame=([0-9a-f]+)',opened.content[0].text)[1]
                    before=(folder/'state.json').read_bytes()
                    for name,payload in [
                        ('map_input',{'action':'triple','start':[513,673]}),
                        ('map_input',{'action':'drag','start':[342,405]}),
                        ('map_file',{'action':'print_file','filename':'accidental.svg'}),
                        ('map_handoff',{'filename':'x.svg','room':'x','desk':'x','printed_line':'x'})]:
                        with self.subTest(name=name):
                            result=await client.call_tool(name,{'frame':frame,**payload})
                            self.assertTrue(result.is_error);self.assertTrue(all(x.type=='text' for x in result.content))
                            self.assertEqual((folder/'state.json').read_bytes(),before)
                            self.assertEqual(list((folder/'versions').iterdir()),[])
                    saved=await client.call_tool('map_file',{'frame':frame,'action':'submit_review','filename':'valid-review.svg'})
                    self.assertFalse(saved.is_error)
                    self.assertEqual(base64.b64decode(saved.content[1].data),(DATA/'dispatch.png').read_bytes())
                    self.assertTrue((folder/'files/valid-review.svg').is_file())
                    self.assertFalse((folder/'files/accidental.svg').exists())
        with tempfile.TemporaryDirectory() as tmp:asyncio.run(exercise(Path(tmp)))
if __name__=='__main__':unittest.main()
