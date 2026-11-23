// A game that's slow to start, in the milestone 014 design: on the
// ground, the game's tile as home draws it (its cover and name, 400 px),
// "Starting <name>..." under it and a bar whose block sweeps, the
// download bar's colours. Most carts are in front within a second on the
// Pi, which this waits out (console.py, LAUNCH_SHOW_S); a Godot one took
// 9 s, a blank screen until now. It stays until the game's first frame,
// the game's window held below ours, and goes with a clear frame before
// the supervisor raises the game: the frame left here is what a later
// Home raises (backend.py). With a supervisor that won't hold the game, it
// goes when the runner says it has loaded the cart.
import QtQuick

Item {
    id: launching
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.launch
    readonly property bool art: info.cover !== undefined && info.cover.bg !== undefined

    visible: shown

    RoomGlass {
        anchors.centerIn: launchContent
        width: Math.min(launching.width - 160 * launching.u,
                        Math.max(504 * launching.u, title.implicitWidth + 96 * launching.u,
                                 note.implicitWidth + 96 * launching.u))
        height: launchContent.height + 72 * launching.u
    }

    Column {
        id: launchContent
        anchors.centerIn: parent
        width: 960 * launching.u

        Tile {
            objectName: "launchCover"
            visible: launching.art
            anchors.horizontalCenter: parent.horizontalCenter
            kind: "game"
            name: launching.info.name || ""
            cover: launching.info.cover || {}
            target: 400 * launching.u
        }

        Item { width: 1; height: 56 * launching.u; visible: launching.art }

        Text {
            id: title
            objectName: "launchTitle"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: launching.info.title || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 40 * launching.u
            font.letterSpacing: -0.4 * launching.u
        }

        Item { width: 1; height: 36 * launching.u }

        // A sweep: the runner says nothing about its progress. XAnimators
        // run on the render thread, so the GUI thread isn't woken for each
        // frame.
        Rectangle {
            id: track
            anchors.horizontalCenter: parent.horizontalCenter
            width: 400 * launching.u
            height: 12 * launching.u
            radius: height / 2
            color: Theme.raised2
            clip: true

            Rectangle {
                id: sweep
                width: track.width / 4
                height: track.height
                radius: track.radius
                color: Theme.text
            }

            SequentialAnimation {
                running: launching.shown && !root.frozen
                loops: Animation.Infinite
                onRunningChanged: backend.anim("progress", running)
                XAnimator { target: sweep; from: 0; to: track.width - sweep.width; duration: 900; easing.type: Easing.InOutSine }
                XAnimator { target: sweep; from: track.width - sweep.width; to: 0; duration: 900; easing.type: Easing.InOutSine }
            }
        }

        Item { width: 1; height: 36 * launching.u }

        // Some games take a while: said from LAUNCH_SLOW_S. The space is
        // kept, so nothing moves when it comes.
        Text {
            id: note
            objectName: "launchNote"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            textFormat: Text.PlainText
            text: launching.info.note || " "
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 30 * launching.u
        }
    }

    // B cancels (milestone 016), where every screen has its hints.
    Hints {
        objectName: "launchHints"
        anchors.right: parent.right
        anchors.rightMargin: 120 * launching.u
        y: parent.height - (48 + 56) * launching.u
        hints: backend.hints
    }
}
