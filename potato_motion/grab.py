"""Copy the pixels Blender already shows. Nothing is rendered again."""
import ctypes
import os
import sys
import numpy as np

def available():return sys.platform=='win32'

def _api():
    from ctypes import wintypes as T
    P=ctypes.c_void_p
    I=ctypes.c_int
    user,gdi=ctypes.WinDLL('user32'),ctypes.WinDLL('gdi32')
    for lib,name,result,args in (
            (user,'GetDC',P,[P]),(user,'ReleaseDC',I,[P,P]),(user,'GetClientRect',T.BOOL,[P,P]),(user,'PrintWindow',T.BOOL,[P,P,T.UINT]),
            (user,'GetWindowThreadProcessId',T.DWORD,[P,P]),(user,'IsWindowVisible',T.BOOL,[P]),(user,'GetForegroundWindow',P,[]),
            (user,'EnumWindows',T.BOOL,[P,P]),
            (gdi,'CreateCompatibleDC',P,[P]),(gdi,'CreateDIBSection',P,[P,P,T.UINT,P,P,T.DWORD]),(gdi,'SelectObject',P,[P,P]),
            (gdi,'DeleteObject',T.BOOL,[P]),(gdi,'DeleteDC',T.BOOL,[P])):
        f=getattr(lib,name)
        f.restype,f.argtypes=result,args
    return user,gdi,T

def window(w,h):
    """Blender's own window with this drawing size, or None."""
    user,_,T=_api()
    found=[]
    def look(handle,_):
        pid,box=T.DWORD(),T.RECT()
        user.GetWindowThreadProcessId(handle,ctypes.byref(pid))
        if pid.value==os.getpid() and user.IsWindowVisible(handle):
            user.GetClientRect(handle,ctypes.byref(box))
            if (box.right,box.bottom)==(w,h):found.append(handle)
        return True
    call=ctypes.WINFUNCTYPE(T.BOOL,ctypes.c_void_p,ctypes.c_void_p)(look)
    user.EnumWindows(ctypes.cast(call,ctypes.c_void_p),None)
    front=user.GetForegroundWindow()
    return front if front in found else found[0] if found else None

def pixels(handle,w,h,rect):
    """RGB rows, bottom up, of rect (x0, y0, x1, y1) counted from the lower left. Other programs in front are not in it."""
    user,gdi,_=_api()
    x0,y0,x1,y1=rect
    dc=user.GetDC(handle)
    memory=gdi.CreateCompatibleDC(dc)
    head=(ctypes.c_int32*10)(40,w,h,1|32<<16)
    bits=ctypes.c_void_p()
    bitmap=gdi.CreateDIBSection(dc,head,0,ctypes.byref(bits),None,0)
    old=gdi.SelectObject(memory,bitmap) if bitmap else None
    try:
        # Client area only, with what the graphics card drew. A positive height keeps the rows bottom up.
        if not bitmap or not user.PrintWindow(handle,memory,3):return None
        view=np.ctypeslib.as_array(ctypes.cast(bits,ctypes.POINTER(ctypes.c_uint8)),(h,w,4))
        rows=view[y0:y1,x0:x1,2::-1].copy()
    finally:
        if bitmap:
            gdi.SelectObject(memory,old)
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(handle,dc)
    return rows if rows.any() else None