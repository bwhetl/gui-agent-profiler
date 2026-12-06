"""已登录客体内枚举并切换主屏分辨率，不控制 Hyper-V 电源。"""


class WindowsDisplay:
    def __init__(self, api=None):
        if api is None:
            import win32api
            api=win32api
        self.api=api

    @staticmethod
    def dimensions(mode):
        return {'width':mode.PelsWidth,'height':mode.PelsHeight}

    def enumerate(self):
        current=self.api.EnumDisplaySettings(None,-1)
        modes={};index=0
        while True:
            try:
                mode=self.api.EnumDisplaySettings(None,index)
            except self.api.error:
                break
            index+=1
            if mode.BitsPerPel!=current.BitsPerPel or mode.DisplayOrientation!=current.DisplayOrientation:
                continue
            key=(mode.PelsWidth,mode.PelsHeight)
            if key not in modes or mode.DisplayFrequency==current.DisplayFrequency:
                modes[key]=mode
        return current,modes

    def info(self):
        current,modes=self.enumerate()
        return {'current':self.dimensions(current),'modes':[{'width':w,'height':h}
            for w,h in sorted(modes,key=lambda size:(size[0]*size[1],size[0]),reverse=True)]}

    def apply(self,width,height):
        if type(width) is not int or type(height) is not int:
            raise ValueError('分辨率必须是整数')
        before,modes=self.enumerate()
        if (width,height) not in modes:
            raise ValueError('虚拟机驱动不支持这个分辨率')
        selected=modes[width,height]
        if self.dimensions(before)=={'width':width,'height':height}:
            return {'before':self.dimensions(before),'current':self.dimensions(before),'changed':False}
        test=self.api.ChangeDisplaySettings(selected,2)  # CDS_TEST，无配置写入。
        if test!=0:
            raise ValueError('驱动拒绝此显示模式，未切换：'+str(test))
        result=self.api.ChangeDisplaySettings(selected,1)  # CDS_UPDATEREGISTRY，保存默认设置。
        actual=self.api.EnumDisplaySettings(None,-1)
        if result!=0 or self.dimensions(actual)!={'width':width,'height':height}:
            raise RuntimeError('分辨率未确认生效，请刷新当前值；返回码 '+str(result))
        return {'before':self.dimensions(before),'current':self.dimensions(actual),'changed':True}
