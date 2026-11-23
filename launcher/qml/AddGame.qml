// Add a game, in milestone 014's design: the heading and a line on what to
// type, the address field, one line under it (what went wrong, what's
// happening), and the on-screen keyboard. The keyboard's logic is
// couchmix_launcher/osk.py, run by the backend; this draws its layout as
// raised keys, Add game in the accent, and moves the focus (the ring
// with its gap of ground, as Settings' rows have it) to the focused key,
// or the field, in 150 ms.
import QtQuick

Fader {
    id: kbs

    readonly property real u: root.u
    readonly property real edge: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 72 * u
    readonly property var kb: backend.kb
    readonly property bool shift: kb.shift === true

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    RoomGlass {
        x: kbs.edge - padding
        y: heading.y - padding
        width: kbs.width - 2 * x
        height: keys.y + keys.height + padding - y
    }

    Text {
        id: heading
        x: kbs.edge
        y: 160 * kbs.u
        textFormat: Text.PlainText
        text: "Add a game"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * kbs.u
        font.letterSpacing: -0.48 * kbs.u
    }
    Text {
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Type the address of a .cmx file. A keyboard works too, and Ctrl+V pastes."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * kbs.u
    }

    Rectangle {
        id: field
        objectName: "addField"
        x: kbs.edge
        y: 276 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 96 * kbs.u
        radius: 18 * kbs.u
        color: Theme.raised

        TextMetrics {
            id: before
            font: fieldText.font
            text: kbs.kb.before !== undefined ? kbs.kb.before : (kbs.kb.text || "").substring(0, kbs.kb.cursor || 0)
        }

        // The address scrolls so the caret stays in the field; scrolled, a
        // "…" at the left says the start is off that way, and the address
        // shows after it.
        Item {
            id: inside
            anchors.fill: parent
            anchors.leftMargin: 31 * kbs.u
            anchors.rightMargin: 31 * kbs.u
            readonly property real caretX: before.advanceWidth
            readonly property bool over: caretX > width - 8 * kbs.u

            Text {
                id: dots
                visible: inside.over
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "…"
                color: Theme.muted
                font: fieldText.font
            }
            Item {
                id: clipper
                x: inside.over ? dots.implicitWidth + 4 * kbs.u : 0
                width: parent.width - x
                height: parent.height
                clip: true
                readonly property real shift: Math.max(0, inside.caretX - width + 8 * kbs.u)

                Text {
                    id: fieldText
                    x: -clipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: kbs.kb.text || ""
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 36 * kbs.u
                }
                Rectangle {
                    objectName: "caret"
                    x: inside.caretX - clipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    width: 3 * kbs.u
                    height: 48 * kbs.u
                    color: Theme.text  // the ring's orange is 2.8:1 on the field in light
                }
            }
        }
    }

    // One line under the field: what went wrong (with the icon a tile's
    // badge has for it), or what's happening.
    Item {
        id: note
        objectName: "addNote"
        readonly property bool bad: kbs.kb.tone === "bad"
        x: kbs.edge
        y: 388 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 34 * kbs.u
        visible: (kbs.kb.note || "") !== ""

        Icon {
            visible: note.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * kbs.u
            height: width
            path: note.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: note.bad ? 40 * kbs.u : 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x
            textFormat: Text.PlainText
            text: kbs.kb.note || ""
            color: kbs.toneColor(kbs.kb.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * kbs.u
            elide: Text.ElideRight
        }
    }

    Item {
        id: keys
        objectName: "keys"
        x: kbs.edge
        y: 446 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 6 * kbs.keyH + 5 * kbs.gap

        Repeater {
            model: backend.kbLayout
            delegate: Rectangle {
                required property var modelData
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: modelData.action === "shift" && kbs.shift
                readonly property bool word: modelData.label.length > 1
                objectName: "key"
                x: modelData.col * (kbs.colW + kbs.gap)
                y: modelData.row * (kbs.keyH + kbs.gap)
                width: modelData.span * kbs.colW + (modelData.span - 1) * kbs.gap
                height: kbs.keyH
                radius: 14 * kbs.u
                color: done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * kbs.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: kbs.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * kbs.u
                }
            }
        }
    }

    // The focus: the accent ring and, inside it, 5 px of ground over the
    // edge of the focused key (or the field), moving to the next one.
    Item {
        id: ring
        objectName: "addFocus"
        readonly property bool onField: (kbs.kb.row === undefined ? -1 : kbs.kb.row) < 0
        readonly property int row: kbs.kb.row || 0
        readonly property int col: kbs.kb.col || 0
        readonly property int span: kbs.kb.span || 1
        readonly property bool animate: kbs.active && root.live
        readonly property real r: onField ? field.radius : 14 * kbs.u
        x: onField ? field.x : keys.x + col * (kbs.colW + kbs.gap)
        y: onField ? field.y : keys.y + row * (kbs.keyH + kbs.gap)
        width: onField ? field.width : span * kbs.colW + (span - 1) * kbs.gap
        height: onField ? field.height : kbs.keyH
        Behavior on x { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on y { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on width { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }
        Behavior on height { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }

        Rectangle {
            x: -6 * kbs.u
            y: x
            width: parent.width + 12 * kbs.u
            height: parent.height + 12 * kbs.u
            radius: ring.r + 6 * kbs.u
            color: "transparent"
            border.width: 6 * kbs.u
            border.color: Theme.ring
        }
        Rectangle {
            anchors.fill: parent
            radius: ring.r
            color: "transparent"
            border.width: 5 * kbs.u
            border.color: Theme.ground
        }
    }
}
