"""显示切换与跨任务互斥边界；不修改测试机的显示配置。"""
import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'runtime/app'))
from display_settings import WindowsDisplay
from vm_lease import VmLease,VmBusy
from tests.test_runtime import RuntimeCase,CLEAN


def mode(w,h):
    return SimpleNamespace(PelsWidth=w,PelsHeight=h,BitsPerPel=32,DisplayOrientation=0,DisplayFrequency=60)


class FakeApi:
    error=IndexError
    def __init__(self):
        self.current=mode(2560,1440);self.modes=[mode(1920,1080),mode(2560,1440)]
        self.calls=[];self.test_result=0
    def EnumDisplaySettings(self,device,index):
        return self.current if index==-1 else self.modes[index]
    def ChangeDisplaySettings(self,selected,flags):
        self.calls.append(flags)
        if flags==2:return self.test_result
        self.current=selected
        return 0


class DisplayTests(unittest.TestCase):
    def test_unsupported_and_invalid_modes_never_change_display(self):
        api=FakeApi();display=WindowsDisplay(api)
        for dimensions in [(1,1),(True,1080),('1920',1080)]:
            with self.assertRaises(ValueError):display.apply(*dimensions)
        self.assertEqual(api.calls,[])

    def test_driver_test_failure_does_not_apply(self):
        api=FakeApi();api.test_result=-2
        with self.assertRaises(ValueError):WindowsDisplay(api).apply(1920,1080)
        self.assertEqual(api.calls,[2]);self.assertEqual(api.current.PelsWidth,2560)

    def test_apply_confirms_actual_and_same_mode_has_no_mutation(self):
        api=FakeApi();display=WindowsDisplay(api)
        self.assertFalse(display.apply(2560,1440)['changed'])
        self.assertEqual(api.calls,[])
        result=display.apply(1920,1080)
        self.assertEqual(result['current'],{'width':1920,'height':1080})
        self.assertEqual(api.calls,[2,1])


class DisplayLeaseTests(RuntimeCase):
    def test_active_task_and_external_lease_block_display(self):
        controller=self.controller();controller.session='active'
        with self.assertRaises(VmBusy):controller.display({'action':'set','width':1920,'height':1080})
        controller.guest_rpc.assert_not_called();controller.session=None
        outside=VmLease(self.config['lease_root'],self.config['vm_id']);outside.acquire('other-agent')
        try:
            with self.assertRaises(VmBusy):controller.display({'action':'list'})
            controller.guest_rpc.assert_not_called()
        finally:outside.release()

    def test_lease_is_held_through_guest_rpc_and_released_on_failure(self):
        controller=self.controller();observer=VmLease(self.config['lease_root'],self.config['vm_id'])
        def rpc(method,*args,**kwargs):
            self.assertTrue(observer.snapshot()['occupied'])
            if method=='status':return copy.deepcopy(CLEAN)
            raise RuntimeError('模拟客体异常')
        controller.guest_rpc=Mock(side_effect=rpc)
        with self.assertRaises(RuntimeError):controller.display({'action':'set','width':1920,'height':1080})
        self.assertFalse(observer.snapshot()['occupied'])


if __name__=='__main__':unittest.main()
