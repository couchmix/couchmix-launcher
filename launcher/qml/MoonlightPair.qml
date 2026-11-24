// Pair a Sunshine PC for Moonlight streaming (Milestone 023):
// LAN discovery, manual IP entry via OSK, room-readable 4-digit PIN,
// Sunshine setup QR code, live pairing status, and one-press post-pair
// "Pin Steam Big Picture to Home" prompt.
import QtQuick

Fader {
    id: pair
    readonly property real u: root.u
    readonly property var info: backend.moonlightPair || ({})
    readonly property string mode: info.mode || "discover"
    readonly property var kb: info.kb || ({})
    readonly property bool shift: kb.shift === true
    readonly property real edge: surface.contentInset
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 66 * u

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: pair.mode === "manual_ip" ? ipKeys.y + ipKeys.height
                       : pair.mode === "pin" ? Math.max(pinColumn.y + pinColumn.height, pinQrCol.y + pinQrCol.height)
                       : pair.mode === "discover" ? Math.max(discoverColumn.y + discoverColumn.height, discoverQrCol.y + discoverQrCol.height)
                       : postColumn.y + postColumn.height
    }

    PaneHeading {
        pane: surface
        text: pair.mode === "manual_ip" ? "Enter PC address"
              : pair.mode === "pin" ? "Pair with " + (pair.info.hostName || "your PC")
              : pair.mode === "paired" ? "PC paired"
              : pair.mode === "failed" ? "Pairing failed"
              : "Stream from PC"
    }

    // ── Mode 1: Discover LAN PCs ──
    Column {
        id: discoverColumn
        objectName: "moonlightDiscover"
        visible: pair.mode === "discover"
        x: pair.edge
        y: 236 * pair.u
        width: 960 * pair.u
        spacing: 16 * pair.u

        Text {
            objectName: "moonlightDiscoverStatus"
            width: parent.width
            textFormat: Text.PlainText
            text: pair.info.discovering === true ? "Scanning local network for Sunshine PCs..."
                  : (pair.info.discoverError || "") !== "" ? pair.info.discoverError
                  : "Choose a PC on your network, or enter its IP address manually."
            color: (pair.info.discoverError || "") !== "" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * pair.u
            wrapMode: Text.Wrap
            maximumLineCount: 2
        }

        Column {
            width: parent.width
            spacing: 10 * pair.u
            Repeater {
                model: pair.info.rows || []
                delegate: Ringed {
                    required property var modelData
                    objectName: "moonlightPairRow"
                    width: parent.width
                    height: 80 * pair.u
                    focused: modelData.focused === true && !root.modalOpen
                    fill: focused ? Theme.focusTint : Theme.glassRow

                    Text {
                        id: rowLabel
                        x: 28 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width * 0.52
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: parent.modelData.label || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pair.u
                    }
                    Text {
                        anchors.right: parent.right
                        anchors.rightMargin: 28 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width * 0.42
                        horizontalAlignment: Text.AlignRight
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: parent.modelData.detail || ""
                        color: parent.focused ? Theme.focusDetail : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 26 * pair.u
                    }
                }
            }
        }
    }

    Column {
        id: discoverQrCol
        visible: pair.mode === "discover"
        x: pair.width - pair.edge - 380 * pair.u
        y: 236 * pair.u
        width: 380 * pair.u
        spacing: 20 * pair.u

        QrCode {
            objectName: "moonlightDiscoverQr"
            anchors.horizontalCenter: parent.horizontalCenter
            width: 320 * pair.u
            height: 320 * pair.u
            qrData: pair.info.qr || ({})
        }

        Text {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: "Need Sunshine on your PC? Scan for the setup guide."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 24 * pair.u
        }
    }

    // ── Mode 2: Manual IP / Hostname OSK ──
    Text {
        visible: pair.mode === "manual_ip"
        x: pair.edge
        y: 222 * pair.u
        width: pair.width - 2 * pair.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Type your PC's LAN IP address or hostname (e.g. 192.168.1.50). A keyboard works too."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * pair.u
    }

    Rectangle {
        id: ipField
        visible: pair.mode === "manual_ip"
        readonly property bool selected: (pair.kb.row ?? -1) < 0
        transform: FocusLift { item: ipField; selected: ipField.selected }
        objectName: "moonlightIpField"
        x: pair.edge
        y: 276 * pair.u
        width: pair.width - 2 * pair.edge
        height: 96 * pair.u
        radius: 18 * pair.u
        color: selected ? Theme.focusTint : Theme.raised

        TextMetrics {
            id: ipBefore
            font: ipFieldText.font
            text: pair.kb.before !== undefined ? pair.kb.before : (pair.kb.text || "").substring(0, pair.kb.cursor || 0)
        }

        Item {
            id: ipInside
            anchors.fill: parent
            anchors.leftMargin: 31 * pair.u
            anchors.rightMargin: 31 * pair.u
            readonly property real caretX: ipBefore.advanceWidth
            readonly property bool over: caretX > width - 8 * pair.u

            Text {
                id: ipDots
                visible: ipInside.over
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: "…"
                color: ipField.selected ? Theme.focusDetail : Theme.muted
                font: ipFieldText.font
            }
            Item {
                id: ipClipper
                x: ipInside.over ? ipDots.implicitWidth + 4 * pair.u : 0
                width: parent.width - x
                height: parent.height
                clip: true
                readonly property real shift: Math.max(0, ipInside.caretX - width + 8 * pair.u)

                Text {
                    id: ipFieldText
                    x: -ipClipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    textFormat: Text.PlainText
                    text: pair.kb.text || ""
                    color: ipField.selected ? Theme.focusText : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 36 * pair.u
                }
                Rectangle {
                    x: ipInside.caretX - ipClipper.shift
                    anchors.verticalCenter: parent.verticalCenter
                    width: 3 * pair.u
                    height: 48 * pair.u
                    color: ipField.selected ? Theme.focusText : Theme.text
                }
            }
        }
    }

    Item {
        id: ipNote
        objectName: "moonlightIpNote"
        readonly property bool bad: pair.kb.tone === "bad"
        x: pair.edge
        y: 388 * pair.u
        width: pair.width - 2 * pair.edge
        height: 34 * pair.u
        visible: pair.mode === "manual_ip" && (pair.kb.note || "") !== ""

        Icon {
            visible: ipNote.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * pair.u
            height: width
            path: ipNote.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: ipNote.bad ? 40 * pair.u : 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x
            textFormat: Text.PlainText
            text: pair.kb.note || ""
            color: pair.toneColor(pair.kb.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * pair.u
            elide: Text.ElideRight
        }
    }

    Item {
        id: ipKeys
        objectName: "moonlightIpKeys"
        visible: pair.mode === "manual_ip"
        x: pair.edge
        y: 446 * pair.u
        width: pair.width - 2 * pair.edge
        height: 6 * pair.keyH + 5 * pair.gap

        Repeater {
            model: backend.kbLayout
            delegate: Rectangle {
                id: key
                required property var modelData
                readonly property bool selected: modelData.row === pair.kb.row && modelData.col === pair.kb.col
                transform: FocusLift { item: key; selected: key.selected }
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: modelData.action === "shift" && pair.shift
                readonly property bool word: modelData.label.length > 1
                x: modelData.col * (pair.colW + pair.gap)
                y: modelData.row * (pair.keyH + pair.gap)
                width: modelData.span * pair.colW + (modelData.span - 1) * pair.gap
                height: pair.keyH
                radius: 14 * pair.u
                color: selected ? Theme.focusTint : done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * pair.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.done ? "Pair" : (pair.shift ? parent.modelData.upper : parent.modelData.label)
                    color: parent.selected ? Theme.focusText : parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * pair.u
                }
            }
        }
    }

    // ── Mode 3: 4-Digit PIN Pairing ──
    Column {
        id: pinColumn
        objectName: "moonlightPinPane"
        visible: pair.mode === "pin"
        x: pair.edge
        y: 256 * pair.u
        width: 960 * pair.u
        spacing: 28 * pair.u

        Text {
            objectName: "moonlightPinInstructions"
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: pair.info.instructions || "Open Sunshine on your PC → PIN → enter this code"
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * pair.u
        }

        Rectangle {
            width: 560 * pair.u
            height: 184 * pair.u
            radius: 24 * pair.u
            color: Theme.glassRow

            Text {
                objectName: "moonlightPin"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.pinDisplay || pair.info.pin || "· · · ·"
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 108 * pair.u
                font.letterSpacing: 12 * pair.u
            }
        }

        Text {
            objectName: "moonlightPinStatus"
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: pair.info.pairState === "pairing"
                  ? "Completing secure pairing with " + (pair.info.hostName || "your PC") + "..."
                  : pair.info.pairState === "starting"
                  ? "Contacting " + (pair.info.hostName || "your PC") + "..."
                  : "Waiting for PIN confirmation on " + (pair.info.hostName || "your PC") + "..."
            color: Theme.sky
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * pair.u
        }
    }

    Column {
        id: pinQrCol
        visible: pair.mode === "pin"
        x: pair.width - pair.edge - 380 * pair.u
        y: 256 * pair.u
        width: 380 * pair.u
        spacing: 20 * pair.u

        QrCode {
            objectName: "moonlightSetupQr"
            anchors.horizontalCenter: parent.horizontalCenter
            width: 340 * pair.u
            height: 340 * pair.u
            qrData: pair.info.qr || ({})
        }

        Text {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: "First time setting up Sunshine? Scan for the setup guide."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 24 * pair.u
        }
    }

    // ── Mode 4 & 5: Paired (with one-press Pin Steam Big Picture) / Failed ──
    Column {
        id: postColumn
        objectName: "moonlightPostPane"
        visible: pair.mode === "paired" || pair.mode === "failed"
        x: pair.edge
        y: 264 * pair.u
        width: pair.width - 2 * pair.edge
        spacing: 28 * pair.u

        Row {
            spacing: 20 * pair.u
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                width: 44 * pair.u
                height: width
                path: pair.mode === "paired" ? Theme.icons.check : Theme.icons.bad
                color: pair.mode === "paired" ? Theme.accent : Theme.coral
                stroke: 2.4
            }
            Text {
                objectName: "moonlightPostTitle"
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: pair.mode === "paired"
                      ? "Paired with " + (pair.info.hostName || "your PC") + "!"
                      : (pair.info.error || "Pairing didn't complete. Check the PIN and try again.")
                color: pair.mode === "paired" ? Theme.text : Theme.coral
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 38 * pair.u
            }
        }

        Text {
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            visible: pair.mode === "paired"
            text: pair.info.pinnedSteam === true
                  ? "Steam Big Picture is pinned to your Home screen."
                  : pair.info.steamApp
                  ? "Pin Steam Big Picture to Home to launch your Steam library with one press."
                  : "Browse your PC's apps or pin your favorites to Home."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 30 * pair.u
        }

        Row {
            spacing: 24 * pair.u
            Repeater {
                model: pair.info.buttons || []
                delegate: Ringed {
                    required property int index
                    required property string modelData
                    objectName: "moonlightPostButton"
                    height: 84 * pair.u
                    width: btnText.implicitWidth + 68 * pair.u
                    focused: index === (pair.info.buttonFocus || 0) && !root.modalOpen
                    fill: focused ? Theme.focusTint : Theme.glassRow

                    Text {
                        id: btnText
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * pair.u
                    }
                }
            }
        }
    }
}
