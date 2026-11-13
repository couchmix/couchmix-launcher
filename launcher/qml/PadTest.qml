// Test controller (milestone 016), from a pad's row in Settings >
// Controllers: its buttons, sticks and triggers, live, from couchmix-input's
// test stream (console.padtest_view). Laid out as the pairing screen: the
// title centred, the pad's name and player under it, then the pad drawn
// flat on one raised panel, and under it "Hold B to leave". What's held
// fills with the accent; the rest is the raised step with the text's
// colour. Sticks are wells of ground with a dot that follows the stick;
// triggers are bars that fill as they're pulled, and drive the pad's
// motors (couchmix-input does that, milestone 018). Every press shows
// here, B too; only B held for 2 s leaves, with a ring filling round it.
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
                textFormat: Text.PlainText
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
            textFormat: Text.PlainText
            text: test.info.line || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 32 * test.u
        }

        // The triggers drive the motors (milestone 018): ZL the left, ZR
        // the right, as hard as they're pulled.
        Text {
            objectName: "testMotors"
            width: parent.width
            topPadding: 6 * test.u
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: test.info.motors || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * test.u
        }

        Item { width: 1; height: 32 * test.u }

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

        // Hold B to leave (milestone 018): a tap of B only lights it up on
        // the pad above; held, the ring round its badge fills, and at 2 s
        // the screen goes.
        Row {
            id: hold
            objectName: "testHold"
            readonly property var info: test.info.hold || ({})
            readonly property bool held: info.held === true
            anchors.horizontalCenter: parent.horizontalCenter
            height: 84 * test.u
            spacing: 16 * test.u

            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: hold.info.before || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 32 * test.u
            }
            Item {
                anchors.verticalCenter: parent.verticalCenter
                width: 72 * test.u
                height: width

                Canvas {
                    id: ring
                    objectName: "testHoldRing"
                    property real progress: 0
                    anchors.fill: parent
                    antialiasing: true
                    onProgressChanged: requestPaint()
                    onWidthChanged: requestPaint()
                    onPaint: {
                        const ctx = getContext("2d")
                        ctx.reset()
                        const w = 5 * test.u, r = width / 2 - w / 2
                        ctx.lineWidth = w
                        ctx.lineCap = "round"
                        ctx.strokeStyle = Theme.raised2
                        ctx.beginPath()
                        ctx.arc(width / 2, height / 2, r, 0, 2 * Math.PI)
                        ctx.stroke()
                        if (progress > 0) {
                            ctx.strokeStyle = Theme.ring
                            ctx.beginPath()
                            ctx.arc(width / 2, height / 2, r, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * progress)
                            ctx.stroke()
                        }
                    }
                    // Filling while B is held; empty again the moment it's
                    // let go.
                    NumberAnimation {
                        id: fill
                        target: ring
                        property: "progress"
                        from: 0
                        to: 1
                        duration: hold.info.ms || 2000
                        onRunningChanged: backend.anim("hold", running)
                    }
                    Connections {
                        target: hold
                        function onHeldChanged() {
                            fill.stop()
                            ring.progress = 0
                            if (hold.held && test.active && root.live)
                                fill.start()
                        }
                    }
                    Connections {
                        target: root
                        function onLiveChanged() {
                            if (!root.live) {
                                fill.stop()
                                ring.progress = 0
                            }
                        }
                    }
                    Connections {
                        target: test
                        function onActiveChanged() {
                            if (!test.active) {
                                fill.stop()
                                ring.progress = 0
                            }
                        }
                    }
                    Component.onDestruction: if (fill.running) backend.anim("hold", false)
                }
                Glyph {
                    anchors.centerIn: parent
                    label: hold.info.button || "B"
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: hold.info.after || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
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
            textFormat: Text.PlainText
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
            textFormat: Text.PlainText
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
                textFormat: Text.PlainText
                text: test.labels[s.name] || ""
                color: parent.on ? Theme.onAccent : Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 20 * test.u
            }
        }
    }
}
