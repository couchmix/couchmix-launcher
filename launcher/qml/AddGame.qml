// Add a game, in milestone 014's design: the heading and a line on what to
// type, the address field, one line under it (what went wrong, what's
// happening), and the on-screen keyboard. The keyboard's logic is
// couchmix_launcher/osk.py, run by the backend; this draws its layout as
// raised keys, with Add game in the accent and the focused control enlarged.
import QtQuick

Fader {
    id: kbs

    readonly property real u: root.u
    readonly property real edge: surface.contentInset
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 66 * u
    readonly property var kb: backend.kb
    readonly property bool shift: kb.shift === true

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: keys.y + keys.height
    }

    PaneHeading {
        pane: surface
        text: "Add a game"
    }
    Row {
        id: shortcutBar
        objectName: "addShortcuts"
        anchors.right: parent.right
        anchors.rightMargin: kbs.edge
        y: surface.contentTop
        spacing: 16 * kbs.u

        Rectangle {
            id: itchShortcut
            objectName: "addShortcutItch"
            readonly property bool selected: (kbs.kb.shortcut ?? -1) === 0
            transform: FocusLift { item: itchShortcut; selected: itchShortcut.selected }
            height: 54 * kbs.u
            width: itchShortcutText.implicitWidth + 40 * kbs.u
            radius: 27 * kbs.u
            color: selected ? Theme.focusTint : Theme.glassRow

            Text {
                id: itchShortcutText
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: "Browse itch.io"
                color: itchShortcut.selected ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * kbs.u
            }
        }

        Rectangle {
            id: mlShortcut
            objectName: "addShortcutMoonlight"
            readonly property bool selected: (kbs.kb.shortcut ?? -1) === 1
            transform: FocusLift { item: mlShortcut; selected: mlShortcut.selected }
            height: 54 * kbs.u
            width: mlShortcutText.implicitWidth + 40 * kbs.u
            radius: 27 * kbs.u
            color: selected ? Theme.focusTint : Theme.glassRow

            Text {
                id: mlShortcutText
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: "Stream from PC"
                color: mlShortcut.selected ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * kbs.u
            }
        }
    }
    Text {
        x: kbs.edge
        y: 222 * kbs.u
        width: kbs.width - 2 * kbs.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Type the address of a .cmx file or itch.io game page, or use Drop from Phone / PC in All games. Ctrl+V pastes."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * kbs.u
    }

    Rectangle {
        id: field
        readonly property bool selected: (kbs.kb.row ?? -1) === -1 && (kbs.kb.shortcut ?? -1) < 0
        transform: FocusLift { item: field; selected: field.selected }
        objectName: "addField"
        x: kbs.edge
        y: 276 * kbs.u
        width: kbs.width - 2 * kbs.edge
        height: 96 * kbs.u
        radius: 18 * kbs.u
        color: selected ? Theme.focusTint : Theme.raised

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
                color: field.selected ? Theme.focusDetail : Theme.muted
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
                    color: field.selected ? Theme.focusText : Theme.text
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
                    color: field.selected ? Theme.focusText : Theme.text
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
                id: key
                required property var modelData
                readonly property bool selected: modelData.row === kbs.kb.row && modelData.col === kbs.kb.col
                transform: FocusLift { item: key; selected: key.selected }
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: modelData.action === "shift" && kbs.shift
                readonly property bool word: modelData.label.length > 1
                objectName: "key"
                x: modelData.col * (kbs.colW + kbs.gap)
                y: modelData.row * (kbs.keyH + kbs.gap)
                width: modelData.span * kbs.colW + (modelData.span - 1) * kbs.gap
                height: kbs.keyH
                radius: 14 * kbs.u
                color: selected ? Theme.focusTint : done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * kbs.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: kbs.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.selected ? Theme.focusText : parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * kbs.u
                }
            }
        }
    }

}
