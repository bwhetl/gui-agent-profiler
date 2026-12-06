"""客体会话的普通键鼠输入门禁；只在专用虚拟机中启用。"""
import threading
import time

AGENT_INPUT_TAG=0x47554941


class InputGate:
    def __init__(self):
        self.lock=threading.RLock()
        self.owner='human'
        self.epoch=0
        self.blocked={'keyboard':0,'mouse':0}
        self.last_blocked=None
        self.human_keys=set();self.human_buttons=set()
        self.quarantined_keys=set();self.quarantined_buttons=set()

    def transition(self,owner):
        if owner not in ('human','agent','blocked'):raise ValueError('输入控制权无效')
        with self.lock:
            if owner=='agent' and (self.human_keys or self.human_buttons):
                raise RuntimeError('请先松开虚拟机中按住的键和鼠标按钮，再点击继续')
            if owner!=self.owner:self.owner=owner;self.epoch+=1
            return self.snapshot()

    def snapshot(self):
        with self.lock:
            return {'owner':self.owner,'epoch':self.epoch,'blocked':dict(self.blocked),'last_blocked':self.last_blocked,
                    'human_held_keys':sorted(self.human_keys),'human_held_buttons':sorted(self.human_buttons)}

    def _blocked(self,kind,**values):
        self.blocked[kind]+=1
        self.last_blocked={'kind':kind,'time':time.time(),**values}

    def keyboard(self,message,vk,flags,tag):
        if tag==AGENT_INPUT_TAG:return False
        up=message in (0x101,0x105)
        with self.lock:
            if up and vk in self.human_keys:
                self.human_keys.discard(vk)
                return False
            deny=self.owner!='human' or vk in self.quarantined_keys
            if deny:
                if up:self.quarantined_keys.discard(vk)
                else:self.quarantined_keys.add(vk)
                self._blocked('keyboard',message=message,vk=vk,flags=flags)
                return True
            if up:self.human_keys.discard(vk)
            else:self.human_keys.add(vk)
            return False

    def mouse(self,message,point,flags,tag):
        if tag==AGENT_INPUT_TAG:return False
        buttons={0x201:('left',False),0x202:('left',True),0x204:('right',False),0x205:('right',True),
                 0x207:('middle',False),0x208:('middle',True),0x20b:('x',False),0x20c:('x',True)}
        button,up=buttons.get(message,(None,False))
        with self.lock:
            if up and button in self.human_buttons:
                self.human_buttons.discard(button)
                return False
            deny=self.owner!='human' or button in self.quarantined_buttons
            if deny:
                if button:
                    if up:self.quarantined_buttons.discard(button)
                    else:self.quarantined_buttons.add(button)
                self._blocked('mouse',message=message,point=list(point),flags=flags)
                return True
            if button:
                if up:self.human_buttons.discard(button)
                else:self.human_buttons.add(button)
            return False
