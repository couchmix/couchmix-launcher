// A game that's slow to start: its cover, "Starting <name>..." and a bar
// that sweeps. Most carts are in front within a second on the Pi, which
// this waits out (console.py, LAUNCH_SHOW_S); a Godot one took 9 s, a
// blank screen until now. It stays until the game's first frame, the
// game's window held below ours, and goes with a clear frame before the
// supervisor raises the game: the frame left here is what a later Home
// raises (backend.py). With a supervisor that won't hold the game, it
// goes when the runner says it has loaded the cart.
import QtQuick

Item {
    id: launching
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.launch

    visible: shown

    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0.0; color: root.cBgTop }
            GradientStop { position: 1.0; color: root.cBg }
        }
    }

    Cover {
        id: cover
        objectName: "launchCover"
        visible: launching.info.cover !== undefined && launching.info.cover.bg !== undefined
        width: 320 * launching.u
        height: width
        anchors.horizontalCenter: parent.horizontalCenter
        y: 230 * launching.u
        spec: launching.info.cover || {}
    }

    Text {
        id: title
        objectName: "launchTitle"
        anchors.horizontalCenter: parent.horizontalCenter
        y: 600 * launching.u
        width: parent.width - 240 * launching.u
        horizontalAlignment: Text.AlignHCenter
        elide: Text.ElideRight
        text: launching.info.title || ""
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 52 * launching.u
        font.bold: true
    }

    // A sweep: the runner says nothing about its progress. XAnimators run
    // on the render thread, so the GUI thread isn't woken for each frame.
    Rectangle {
        id: track
        anchors.horizontalCenter: parent.horizontalCenter
        y: title.y + title.height + 44 * launching.u
        width: 560 * launching.u
        height: 14 * launching.u
        radius: height / 2
        color: root.cPanel
        clip: true

        Rectangle {
            id: sweep
            width: track.width / 5
            height: track.height
            radius: track.radius
            color: root.cBusy
        }

        SequentialAnimation {
            running: launching.shown && !root.frozen
            loops: Animation.Infinite
            onRunningChanged: backend.anim("progress", running)
            XAnimator { target: sweep; from: 0; to: track.width - sweep.width; duration: 900; easing.type: Easing.InOutSine }
            XAnimator { target: sweep; from: track.width - sweep.width; to: 0; duration: 900; easing.type: Easing.InOutSine }
        }
    }

    Text {
        objectName: "launchNote"
        anchors.horizontalCenter: parent.horizontalCenter
        y: track.y + 70 * launching.u
        text: launching.info.note || ""
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 32 * launching.u
    }
}
