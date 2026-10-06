// Test controller (milestone 016), from a pad's row in Settings >
// Controllers: its buttons, sticks and triggers, live, from couchmix-input's
// test stream (console.padtest_view). Laid out as the pairing screen: the
// title centred, the pad's name and player under it, then the pad drawn
// flat on one raised panel, and Rumble, the screen's one button. What's
// held fills with the accent; the rest is the raised step with the text's
// colour. Sticks are wells of ground with a dot that follows the stick;
// triggers are bars that fill as they're pulled. Every press shows here,
// and only B leaves.
import QtQuick

Fader {
    id: test

    readonly property real u: root.u
    readonly property var info: backend.padtest
    readonly property var labels: info.labels || ({})
    readonly property var held: info.held || []

    function down(b) {
        return test.held.indexOf(b) >= 0
    }

    Column {
        id: page
        objectName: "testPage"
        x: (test.width - width) / 2
        y: 196 * test.u
        width: 1200 * test.u

        Item {
            width: parent.width
            height: 70.4 * test.u
            Text {
                objectName: "testTitle"
                anchors.centerIn: parent
                text: test.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * test.u
                font.letterSpacing: -0.64 * test.u
            }
        }

        Item { width: 1; height: 16 * test.u }

        Text {
            objectName: "testLine"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            text: test.info.line || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 32 * test.u
        }

        Item { width: 1; height: 40 * test.u }

        // The pad, 1200 by 440, its parts placed as on an Xbox-shaped pad.
        Rectangle {
            id: panel
            objectName: "testPad"
            width: parent.width
            height: 440 * test.u
            radius: 30 * test.u
            color: Theme.raised

            Trigger { x: 72 * test.u; y: 28 * test.u; name: "lt"; level: test.info.lt || 0 }
            Trigger { x: (1200 - 72 - 260) * test.u; y: 28 * test.u; name: "rt"; level: test.info.rt || 0 }
            Key { x: 72 * test.u; y: 84 * test.u; width: 260 * test.u; height: 52 * test.u; name: "lb" }
            Key { x: (1200 - 72 - 260) * test.u; y: 84 * test.u; width: 260 * test.u; height: 52 * test.u; name: "rb" }

            Stick { cx: 200; cy: 270; name: "ls"; sx: test.info.lx || 0; sy: test.info.ly || 0 }
            Stick { cx: 800; cy: 330; name: "rs"; sx: test.info.rx || 0; sy: test.info.ry || 0 }

            // The d-pad: four keys round a centre.
            Key { pos: Qt.point(400, 330 - 58); width: 54 * test.u; height: width; name: "up"; arrow: 0 }
            Key { pos: Qt.point(400, 330 + 58); width: 54 * test.u; height: width; name: "down"; arrow: 180 }
            Key { pos: Qt.point(400 - 58, 330); width: 54 * test.u; height: width; name: "left"; arrow: 270 }
            Key { pos: Qt.point(400 + 58, 330); width: 54 * test.u; height: width; name: "right"; arrow: 90 }

            // The face buttons, by position: a the bottom one.
            Key { pos: Qt.point(1000, 270 + 70); width: 66 * test.u; height: width; name: "a"; round: true }
            Key { pos: Qt.point(1000 + 70, 270); width: 66 * test.u; height: width; name: "b"; round: true }
            Key { pos: Qt.point(1000 - 70, 270); width: 66 * test.u; height: width; name: "x"; round: true }
            Key { pos: Qt.point(1000, 270 - 70); width: 66 * test.u; height: width; name: "y"; round: true }

            // Back, Home and Start in the middle.
            Key { pos: Qt.point(470, 196); width: 120 * test.u; height: 48 * test.u; name: "back"; small: true }
            Key { pos: Qt.point(600, 196); width: 120 * test.u; height: 48 * test.u; name: "guide"; small: true }
            Key { pos: Qt.point(730, 196); width: 120 * test.u; height: 48 * test.u; name: "start"; small: true }
        }

        Item { width: 1; height: 32 * test.u }

        // Rumble: A buzzes the pad (and shows on it, as every press does).
        Ringed {
            objectName: "testRumble"
            anchors.horizontalCenter: parent.horizontalCenter
            width: 300 * test.u
            height: 84 * test.u
            focused: true
            fill: Theme.raised
            Text {
                anchors.centerIn: parent
                text: test.info.rumble || "Rumble"
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 32 * test.u
            }
        }
    }

    // A button: placed by its top-left (x, y) or its centre (pos, in the
    // panel's 1200 by 440 units). Lit while held. A d-pad key draws an
    // arrow, the rest their names.
    component Key: Rectangle {
        id: k
        objectName: "testKey"
        property string name
        property point pos: Qt.point(-1, -1)
        property real arrow: -1
        property bool round
        property bool small
        readonly property bool on: test.down(name)
        x: pos.x * test.u - width / 2
        y: pos.y * test.u - height / 2
        radius: round ? width / 2 : small ? height / 2 : 14 * test.u
        color: on ? Theme.accent : Theme.raised2

        Text {
            visible: k.arrow < 0 && k.label !== "≡"
            anchors.centerIn: parent
            text: k.label
            color: k.on ? Theme.onAccent : Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: (k.small ? 22 : k.round ? 28 : 24) * test.u
        }
        readonly property string label: test.labels[name] || ""
        Icon {
            visible: k.arrow >= 0 || k.label === "≡"
            anchors.centerIn: parent
            width: 28 * test.u
            height: width
            rotation: Math.max(0, k.arrow)
            path: k.label === "≡" ? Theme.icons.menu : Theme.icons.arrow
            color: k.on ? Theme.onAccent : Theme.text
            stroke: 2.6
        }
    }

    // A trigger: its name on a bar of ground that fills as it's pulled.
    component Trigger: Rectangle {
        id: t
        objectName: "testTrigger"
        property string name
        property real level
        width: 260 * test.u
        height: 44 * test.u
        radius: height / 2
        color: Theme.ground
        Rectangle {
            visible: t.level > 0.01
            height: parent.height
            width: Math.max(parent.height, parent.width * Math.min(1, t.level))
            radius: parent.radius
            color: Theme.accent
        }
        Text {
            anchors.centerIn: parent
            text: test.labels[t.name] || ""
            color: t.level > 0.5 ? Theme.onAccent : Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 22 * test.u
        }
    }

    // A stick: a well of ground, 160 across, and the stick's top in it,
    // lit when it's clicked. (cx, cy) is its centre in panel units; sx and
    // sy run from -1 to 1, y down.
    component Stick: Item {
        id: s
        property real cx
        property real cy
        property string name
        property real sx
        property real sy
        readonly property real r: 80 * test.u
        readonly property real knob: 60 * test.u
        x: cx * test.u - r
        y: cy * test.u - r
        width: 2 * r
        height: 2 * r

        Rectangle {
            anchors.fill: parent
            radius: width / 2
            color: Theme.ground
        }
        Rectangle {
            readonly property bool on: test.down(s.name)
            objectName: "testKey"
            x: s.r - s.knob / 2 + s.sx * (s.r - s.knob / 2 - 8 * test.u)
            y: s.r - s.knob / 2 + s.sy * (s.r - s.knob / 2 - 8 * test.u)
            width: s.knob
            height: s.knob
            radius: width / 2
            color: on ? Theme.accent : Theme.raised2
            Text {
                anchors.centerIn: parent
                text: test.labels[s.name] || ""
                color: parent.on ? Theme.onAccent : Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 20 * test.u
            }
        }
    }
}
