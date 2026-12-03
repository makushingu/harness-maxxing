package main

// Several screens (cap follow): Harness Link picks the screen by itself, nothing to choose in Harness.
//   - a picture of Claude (shot without display) shows the screen of the active window, else of the pointer: an app
//     Claude opens or a window the person moves to another screen is followed;
//   - a picture with display (Claude looks at a given screen once) uses that screen;
//   - a zoom (crop) keeps the screen of the picture it zooms into (display of Claude's last picture);
//   - the live view follows the active window too, but not while Claude is acting (it shows Claude's screen then);
//   - an input with display (the screen of Claude's last picture) acts on that screen, so a window changing screen
//     between Claude's picture and its click never sends the click to the wrong place.
// Every change of screen sends a new hello (screen, display) and a line in the live log.

import "fmt"

func (a *agent) screenForShot(r request) {
	switch {
	case r.Crop != nil: // a zoom: the screen of the picture it zooms into (given by the server, else the current one)
		if r.Display != nil {
			a.useScreen(*r.Display)
		}
	case r.Display != nil:
		a.useScreen(*r.Display)
	case r.Live && a.claude.Load():
		return
	default:
		if i := a.be.Focus(); i >= 0 {
			a.useScreen(i)
		}
	}
}

// useScreen switches to screen i (index of Info().Displays, -1 = the main one) when it is not the one in use.
func (a *agent) useScreen(i int) {
	inf := a.be.Info()
	if len(inf.Displays) < 2 {
		return
	}
	if pickDisplay(inf.Displays, i) == inf.Display {
		return
	}
	a.be.SetDisplay(i)
	inf = a.be.Info()
	a.logf("screen: %d -> %d", i, inf.Display)
	if inf.Display < len(inf.Displays) {
		d := inf.Displays[inf.Display]
		a.say(lInfo, fmt.Sprintf("Screen: %s (%dx%d)", d.Name, d.W, d.H))
	}
	a.helloAgain()
}
