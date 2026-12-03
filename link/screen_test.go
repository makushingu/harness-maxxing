package main

import (
	"strings"
	"testing"
)

func twoScreens(t *testing.T) (*agent, *fakeBackend) {
	t.Helper()
	be := newFakeBackend()
	be.info.Displays = []display{{Name: "Main", W: 1920, H: 1080, Main: true}, {Name: "Side", X: 1920, W: 1280, H: 1024}}
	a := newAgent(&Config{Server: "https://a.example.com"}, be, testLog)
	a.fn = newFunctions(t.TempDir(), "https://a.example.com")
	a.access = "control"
	a.noAct.Store(false)
	return a, be
}

func TestScreenFollowsTheActiveWindow(t *testing.T) {
	a, be := twoScreens(t)
	one := 1
	be.focus = 1
	r := a.serve(request{T: "shot", ID: []byte(`1`)})
	if r["t"] != "ok" || r["display"] != 1 || be.info.Display != 1 {
		t.Fatalf("shot did not follow the active window: %v display %d", r["display"], be.info.Display)
	}
	// a zoom stays on the screen of the picture, whatever the focus
	be.focus = 0
	a.serve(request{T: "shot", ID: []byte(`2`), Crop: &cropRect{0, 0, 100, 100}, SW: 1920, SH: 1080})
	if be.info.Display != 1 {
		t.Fatal("a zoom changed the screen")
	}
	// the live view does not move the screen under Claude's feet
	a.claude.Store(true)
	a.serve(request{T: "shot", ID: []byte(`3`), Live: true})
	if be.info.Display != 1 {
		t.Fatal("the live view changed Claude's screen")
	}
	a.claude.Store(false)
	a.serve(request{T: "shot", ID: []byte(`4`), Live: true})
	if be.info.Display != 0 {
		t.Fatal("the live view does not follow the active window when Claude is not acting")
	}
	// Claude looks at a given screen once
	a.serve(request{T: "shot", ID: []byte(`5`), Display: &one})
	if be.info.Display != 1 {
		t.Fatal("display of a shot ignored")
	}
	// a click goes to the screen of Claude's last picture
	a.serve(request{T: "shot", ID: []byte(`6`), Live: true}) // focus 0, Claude not acting: back to 0
	x, y := 10.0, 10.0
	be.ops = nil
	a.serve(request{T: "input", ID: []byte(`7`), A: "click", X: &x, Y: &y, SW: 1280, SH: 1024, Display: &one})
	if be.info.Display != 1 || !strings.Contains(strings.Join(be.ops, ","), "display 1") {
		t.Fatalf("the click was not on Claude's screen: %v", be.ops)
	}
}

func TestOneScreenNeverSwitches(t *testing.T) {
	be := newFakeBackend()
	a := newAgent(&Config{Server: "https://a.example.com"}, be, testLog)
	a.fn = newFunctions(t.TempDir(), "https://a.example.com")
	be.focus = 3
	a.serve(request{T: "shot", ID: []byte(`1`)})
	for _, op := range be.ops {
		if strings.HasPrefix(op, "display") {
			t.Fatal("switched with one screen")
		}
	}
}

func TestDisplayAt(t *testing.T) {
	l := []display{{W: 100, H: 100}, {X: 100, W: 50, H: 50}}
	if displayAt(l, 120, 10) != 1 || displayAt(l, 50, 50) != 0 || displayAt(l, 120, 80) != -1 {
		t.Fatal("displayAt")
	}
}
