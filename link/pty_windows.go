//go:build windows

package main

import (
	"os"
	"sync"
	"unsafe"

	"golang.org/x/sys/windows"
)

// conPty is PowerShell on a Windows pseudo console (ConPTY, Windows 10 1809+), in the home folder.
type conPty struct {
	hpc  windows.Handle
	in   *os.File // what we write: the console's input
	out  *os.File // what we read: the console's output
	proc windows.Handle
	once sync.Once
}

func startPty(cols, rows int) (endpoint, error) {
	fail := func(err error) (endpoint, error) {
		return nil, &opError{"failed", "cannot open a terminal: " + shortErr(err)}
	}
	var inR, inW, outR, outW windows.Handle
	if err := windows.CreatePipe(&inR, &inW, nil, 0); err != nil {
		return fail(err)
	}
	if err := windows.CreatePipe(&outR, &outW, nil, 0); err != nil {
		windows.CloseHandle(inR)
		windows.CloseHandle(inW)
		return fail(err)
	}
	closeAll := func() {
		for _, h := range []windows.Handle{inR, inW, outR, outW} {
			windows.CloseHandle(h)
		}
	}
	var hpc windows.Handle
	if err := windows.CreatePseudoConsole(windows.Coord{X: int16(cols), Y: int16(rows)}, inR, outW, 0, &hpc); err != nil {
		closeAll()
		return fail(err)
	}
	attrs, err := windows.NewProcThreadAttributeList(1)
	if err != nil {
		windows.ClosePseudoConsole(hpc)
		closeAll()
		return fail(err)
	}
	defer attrs.Delete()
	if err := attrs.Update(windows.PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, *(*unsafe.Pointer)(unsafe.Pointer(&hpc)), unsafe.Sizeof(hpc)); err != nil {
		windows.ClosePseudoConsole(hpc)
		closeAll()
		return fail(err)
	}
	si := windows.StartupInfoEx{ProcThreadAttributeList: attrs.List()}
	si.Cb = uint32(unsafe.Sizeof(si))
	cmdline, _ := windows.UTF16PtrFromString("powershell.exe -NoLogo")
	dir, _ := windows.UTF16PtrFromString(homeDir())
	var pi windows.ProcessInformation
	if err := windows.CreateProcess(nil, cmdline, nil, nil, false,
		windows.EXTENDED_STARTUPINFO_PRESENT, nil, dir, &si.StartupInfo, &pi); err != nil {
		windows.ClosePseudoConsole(hpc)
		closeAll()
		return fail(err)
	}
	windows.CloseHandle(pi.Thread)
	windows.CloseHandle(inR) // the console holds its own copies
	windows.CloseHandle(outW)
	return &conPty{hpc: hpc, in: os.NewFile(uintptr(inW), "pty-in"), out: os.NewFile(uintptr(outR), "pty-out"),
		proc: pi.Process}, nil
}

func (p *conPty) Read(b []byte) (int, error)  { return p.out.Read(b) }
func (p *conPty) Write(b []byte) (int, error) { return p.in.Write(b) }

func (p *conPty) Resize(cols, rows int) error {
	return windows.ResizePseudoConsole(p.hpc, windows.Coord{X: int16(cols), Y: int16(rows)})
}

func (p *conPty) Close() error {
	p.once.Do(func() {
		_ = windows.TerminateProcess(p.proc, 1)
		windows.ClosePseudoConsole(p.hpc) // ends the output pipe: the reader returns
		p.in.Close()
		p.out.Close()
		windows.CloseHandle(p.proc)
	})
	return nil
}
