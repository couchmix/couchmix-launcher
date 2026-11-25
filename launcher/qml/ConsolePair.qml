// PlayStation 4 / PlayStation 5 Remote Play pairing flow:
// Discovered console picker (or Manual IP), PS5/PS4 toggle, controller OSK for
// Host IP & Base64 PSN Account ID, 8-digit PIN keypad, and pairing status.
import QtQuick

Fader {
    id: pair
    readonly property real u: root.u
    readonly property var info: backend.consolePair || ({})
    readonly property var discovered: info.discovered || []
    readonly property var visibleDiscovered: discovered.length > 4 ? discovered.slice(0, 4) : discovered
    readonly property var keypad: info.keypad || []
    readonly property string oskField: info.osk_field || ""
    readonly property bool oskOpen: oskField === "psn_account_id" || oskField === "host_ip"
    readonly property var kb: info.kb || ({})
    readonly property bool shift: kb.shift === true
    readonly property real edge: surface.contentInset
    readonly property real kbGap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * kbGap) / 12
    readonly property real keyH: 66 * u

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    WidePane {
        id: surface
        contentBottom: pair.oskOpen
                       ? pairOskKeys.y + pairOskKeys.height
                       : Math.max(leftCol.y + leftCol.height, rightCol.y + rightCol.height)
    }

    PaneHeading {
        pane: surface
        objectName: "pairHeading"
        text: pair.oskField === "host_ip" ? "Enter PlayStation IP"
              : pair.oskField === "psn_account_id" ? "Enter PSN Account ID"
              : "Pair PlayStation"
    }

    // ── Mode 1: Main Pairing Screen (Left: Console info & LAN list, Right: IP, PSN ID, PIN) ──
    Column {
        id: leftCol
        objectName: "pairLeftCol"
        visible: !pair.oskOpen
        x: pair.edge
        y: 232 * pair.u
        width: 780 * pair.u
        spacing: 18 * pair.u

        Text {
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: "On your PlayStation, open Settings → System → Remote Play → Link Device to view the 8-digit PIN."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 26 * pair.u
        }

        Rectangle {
            width: parent.width
            height: 146 * pair.u
            radius: 18 * pair.u
            color: Theme.raised

            Column {
                anchors.fill: parent
                anchors.margins: 22 * pair.u
                spacing: 10 * pair.u

                Row {
                    width: parent.width
                    spacing: 12 * pair.u

                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: "TARGET CONSOLE"
                        color: Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 19 * pair.u
                    }

                    Rectangle {
                        objectName: "pairHostTypeBadge"
                        height: 30 * pair.u
                        width: typeBadgeText.implicitWidth + 20 * pair.u
                        radius: 15 * pair.u
                        color: Theme.focusTint
                        Text {
                            id: typeBadgeText
                            anchors.centerIn: parent
                            textFormat: Text.PlainText
                            text: (pair.info.host_type || "ps5").toUpperCase()
                            color: Theme.focusText
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 18 * pair.u
                        }
                    }
                }

                Text {
                    objectName: "pairHostSummary"
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: (pair.info.host_ip || "") !== ""
                          ? ((pair.info.host_name || (pair.info.manual_host === true ? "Manual IP" : "PlayStation"))
                             + " · " + (pair.info.host_type || "ps5").toUpperCase()
                             + " (" + pair.info.host_ip + ")")
                          : (pair.info.discovering === true
                             ? "Scanning LAN for PlayStation consoles..."
                             : pair.info.manual_host === true
                               ? "Manual IP selected — press A on Host IP to enter it."
                               : "No PlayStation found on LAN yet. Enter IP manually or press Select to scan.")
                    color: (pair.info.host_ip || "") !== "" ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 26 * pair.u
                }

                Text {
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: "Y: Toggle PS5 / PS4 · LB/RB: Switch console / Manual IP · Select: Re-discover"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 20 * pair.u
                }
            }
        }

        Column {
            visible: pair.visibleDiscovered.length > 0
            width: parent.width
            spacing: 8 * pair.u

            Text {
                textFormat: Text.PlainText
                text: "Discovered on local network:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 22 * pair.u
            }

            Repeater {
                model: pair.visibleDiscovered
                delegate: Rectangle {
                    required property var modelData
                    width: parent.width
                    height: 48 * pair.u
                    radius: 12 * pair.u
                    color: modelData.selected === true ? Theme.focusTint : Theme.raised
                    Text {
                        x: 18 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 36 * pair.u
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: (modelData.host_name || "PlayStation")
                              + " (" + (modelData.host_type || "ps5").toUpperCase() + ") · "
                              + (modelData.host_ip || "")
                        color: modelData.selected === true ? Theme.focusText : Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 22 * pair.u
                    }
                }
            }
        }

        Text {
            objectName: "pairPsnHint"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: "Highlight Host IP or PSN Account ID and press A to open the on-screen keyboard."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * pair.u
        }

        Text {
            objectName: "pairStatus"
            visible: pair.info.pairing === true || (pair.info.error || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: pair.info.pairing === true ? "Pairing with PlayStation..." : (pair.info.error || "")
            color: pair.info.pairing === true ? Theme.sky : Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 26 * pair.u
        }
    }

    Column {
        id: rightCol
        objectName: "pairRightCol"
        visible: !pair.oskOpen
        x: pair.edge + 840 * pair.u
        y: 232 * pair.u
        width: pair.width - x - pair.edge
        spacing: 12 * pair.u

        Ringed {
            id: hostIpField
            objectName: "pairHostIpField"
            width: parent.width
            height: 76 * pair.u
            focused: pair.info.edit_field === "host_ip" && !root.modalOpen && pair.info.pairing !== true
            fill: focused ? Theme.focusTint : Theme.raised

            Rectangle {
                anchors.fill: parent
                radius: parent.radius
                color: "transparent"
                border.width: 2 * pair.u
                border.color: hostIpField.focused ? Theme.ring
                              : ((pair.info.host_ip || "") !== "" ? Theme.accent : Theme.raised2)
            }

            Column {
                anchors.fill: parent
                anchors.leftMargin: 18 * pair.u
                anchors.rightMargin: 18 * pair.u
                anchors.topMargin: 8 * pair.u
                anchors.bottomMargin: 8 * pair.u
                spacing: 4 * pair.u

                Row {
                    width: parent.width
                    spacing: 10 * pair.u
                    Text {
                        textFormat: Text.PlainText
                        text: "HOST IP (" + (pair.info.host_type || "ps5").toUpperCase() + ")"
                        color: hostIpField.focused ? Theme.focusDetail : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 16 * pair.u
                    }
                    Text {
                        textFormat: Text.PlainText
                        text: hostIpField.focused ? "· Press A for keyboard" : "· Manual IP"
                        color: hostIpField.focused ? Theme.focusText : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 16 * pair.u
                    }
                }

                Text {
                    objectName: "pairHostIpText"
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: (pair.info.host_ip || "") !== "" ? pair.info.host_ip : "Enter PlayStation IP (e.g. 192.168.1.50)"
                    color: (pair.info.host_ip || "") !== ""
                           ? hostIpField.labelColor
                           : (hostIpField.focused ? Theme.focusDetail : Theme.muted)
                    font.family: Theme.sans
                    font.weight: (pair.info.host_ip || "") !== "" ? Theme.bold : Theme.medium
                    font.pixelSize: 23 * pair.u
                }
            }
        }

        Ringed {
            id: psnField
            objectName: "pairPsnField"
            width: parent.width
            height: 76 * pair.u
            focused: pair.info.edit_field === "psn_account_id" && !root.modalOpen && pair.info.pairing !== true
            fill: focused ? Theme.focusTint : Theme.raised

            Rectangle {
                anchors.fill: parent
                radius: parent.radius
                color: "transparent"
                border.width: 2 * pair.u
                border.color: psnField.focused ? Theme.ring
                              : ((pair.info.error || "") !== "" && (pair.info.psn_account_id || "") === ""
                                 ? Theme.coral
                                 : (pair.info.psn_ready === true ? Theme.accent : Theme.raised2))
            }

            Column {
                anchors.fill: parent
                anchors.leftMargin: 18 * pair.u
                anchors.rightMargin: 18 * pair.u
                anchors.topMargin: 8 * pair.u
                anchors.bottomMargin: 8 * pair.u
                spacing: 4 * pair.u

                Row {
                    width: parent.width
                    spacing: 10 * pair.u

                    Text {
                        textFormat: Text.PlainText
                        text: "PSN ACCOUNT ID"
                        color: psnField.focused ? Theme.focusDetail : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 16 * pair.u
                    }

                    Text {
                        textFormat: Text.PlainText
                        text: psnField.focused ? "· Press A for keyboard" : "· Base64 ID"
                        color: psnField.focused ? Theme.focusText : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 16 * pair.u
                    }
                }

                Text {
                    objectName: "pairPsnAccountId"
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: (pair.info.psn_account_id || "") !== ""
                          ? pair.info.psn_account_id
                          : (pair.info.psn_hint || "Press A to enter your Base64 PSN Account ID")
                    color: (pair.info.psn_account_id || "") !== ""
                           ? psnField.labelColor
                           : (psnField.focused ? Theme.focusDetail : Theme.muted)
                    font.family: Theme.sans
                    font.weight: (pair.info.psn_account_id || "") !== "" ? Theme.bold : Theme.medium
                    font.pixelSize: 23 * pair.u
                }
            }
        }

        Rectangle {
            width: parent.width
            height: 68 * pair.u
            radius: 16 * pair.u
            color: Theme.raised
            border.width: 2 * pair.u
            border.color: pair.info.pin_ready === true ? Theme.accent
                          : ((pair.info.edit_field || "pin") === "pin" ? Theme.ring : Theme.raised2)

            Text {
                objectName: "pairPinDisplay"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.pin_display || "• • • • • • • •"
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 36 * pair.u
                font.letterSpacing: 4 * pair.u
            }
        }

        Grid {
            id: keypadGrid
            objectName: "pairKeypad"
            width: parent.width
            columns: 3
            columnSpacing: 12 * pair.u
            rowSpacing: 10 * pair.u
            readonly property real keyW: (width - 2 * columnSpacing) / 3

            Repeater {
                model: pair.keypad
                delegate: Ringed {
                    required property var modelData
                    width: keypadGrid.keyW
                    height: 58 * pair.u
                    focused: modelData.focused === true && !root.modalOpen && pair.info.pairing !== true
                    fill: focused ? Theme.focusTint : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: modelData.label || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 28 * pair.u
                    }
                }
            }
        }

        Ringed {
            objectName: "pairSubmitButton"
            width: parent.width
            height: 64 * pair.u
            focused: pair.info.pair_focused === true && !root.modalOpen && pair.info.pairing !== true
            fill: focused ? Theme.focusTint : (pair.info.pair_ready === true ? Theme.accent : Theme.raised)
            Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.pairing === true ? "Pairing..." : "Pair console"
                color: parent.focused ? Theme.focusText : (pair.info.pair_ready === true ? Theme.onAccent : Theme.muted)
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 28 * pair.u
            }
        }
    }

    // ── Mode 2: Built-in On-Screen Keyboard Overlay (Host IP or Base64 PSN Account ID) ──
    Text {
        visible: pair.oskOpen
        x: pair.edge
        y: 222 * pair.u
        width: pair.width - 2 * pair.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: pair.oskField === "host_ip"
              ? "Enter your PlayStation's local IP address (e.g. 192.168.1.50). A keyboard works too."
              : "Enter your Base64 PSN Account ID. Press Y for Shift (uppercase letters)."
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * pair.u
    }

    Rectangle {
        id: pairOskField
        objectName: "pairOskField"
        visible: pair.oskOpen
        readonly property bool selected: pair.oskOpen && pair.kb.row !== undefined && pair.kb.row < 0
        transform: FocusLift { item: pairOskField; selected: pairOskField.selected }
        x: pair.edge
        y: 276 * pair.u
        width: pair.width - 2 * pair.edge
        height: 96 * pair.u
        radius: 18 * pair.u
        color: selected ? Theme.focusTint : Theme.raised

        TextMetrics {
            id: oskBefore
            font: oskFieldText.font
            text: pair.kb.before !== undefined ? pair.kb.before : (pair.kb.text || "").substring(0, pair.kb.cursor || 0)
        }

        Item {
            id: oskInside
            anchors.fill: parent
            anchors.leftMargin: 31 * pair.u
            anchors.rightMargin: 31 * pair.u
            clip: true
            readonly property real shiftX: Math.max(0, oskBefore.advanceWidth - width + 8 * pair.u)

            Text {
                id: oskFieldText
                objectName: "pairOskText"
                x: -oskInside.shiftX
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: pair.kb.text || ""
                color: pairOskField.selected ? Theme.focusText : Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * pair.u
            }
            Rectangle {
                x: oskBefore.advanceWidth - oskInside.shiftX
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * pair.u
                height: 48 * pair.u
                color: pairOskField.selected ? Theme.focusText : Theme.text
            }
        }
    }

    Item {
        id: pairOskNote
        objectName: "pairOskNote"
        readonly property bool bad: pair.kb.tone === "bad"
        x: pair.edge
        y: 388 * pair.u
        width: pair.width - 2 * pair.edge
        height: 34 * pair.u
        visible: pair.oskOpen && (pair.kb.note || "") !== ""

        Icon {
            visible: pairOskNote.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * pair.u
            height: width
            path: pairOskNote.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: pairOskNote.bad ? 40 * pair.u : 0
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
        id: pairOskKeys
        objectName: "pairOskKeys"
        visible: pair.oskOpen
        x: pair.edge
        y: 446 * pair.u
        width: pair.width - 2 * pair.edge
        height: 6 * pair.keyH + 5 * pair.kbGap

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
                objectName: "pairOskKey"
                x: modelData.col * (pair.colW + pair.kbGap)
                y: modelData.row * (pair.keyH + pair.kbGap)
                width: modelData.span * pair.colW + (modelData.span - 1) * pair.kbGap
                height: pair.keyH
                radius: 14 * pair.u
                color: selected ? Theme.focusTint : done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * pair.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.done ? "Done" : (pair.shift ? parent.modelData.upper : parent.modelData.label)
                    color: parent.selected ? Theme.focusText : parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * pair.u
                }
            }
        }
    }
}
