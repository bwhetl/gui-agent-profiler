"""File/Open 和 File/Save As 是编辑器原生菜单；读写仅限委托文件。"""
from fixture import *
from xml.etree import ElementTree as ET
def open_file(p,path):
    p.locator('#main_button').click()
    with p.expect_file_chooser(timeout=6000) as fc:p.locator('#tool_open').click()
    fc.value.set_files(str(path))
    p.locator('#heading').wait_for(state='visible')
    p.mouse.move(965,665)
    p.wait_for_timeout(900)
def save_as(p,path):
    p.locator('#main_button').click()
    with p.expect_download(timeout=6000) as event:p.locator('#tool_save_as').click()
    event.value.save_as(str(path))
    assert ET.parse(path).getroot().tag.endswith('}svg')

