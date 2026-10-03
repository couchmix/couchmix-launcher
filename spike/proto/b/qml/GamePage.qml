// A game's page: the cover, Play (or Download) and Back on the left, the
// name and about 300 words on the right. Right moves into the text, where
// up and down scroll it.
import QtQuick

Item {
    id: page
    property bool active
    property int focusIdx: 0
    property real scroll: 0

    readonly property real u: root.u
    readonly property var info: backend.page
    readonly property var labels: info.labels || []
    readonly property bool inText: focusIdx >= labels.length
    readonly property real lineStep: 44 * u
    readonly property real maxScroll: Math.max(0, Math.ceil((body.height - lines.height) / lineStep) * lineStep)

    opacity: active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity {
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("screen", running) }
    }

    function reset() {
        focusIdx = 0
        scroll = 0
    }

    function moveTo(i) {
        if (i === focusIdx)
            return
        var from = focusIdx
        focusIdx = i
        backend.focusMoved("page", from, i)
    }

    function scrollBy(lines) {
        scroll = Math.max(0, Math.min(maxScroll, scroll + lines * lineStep))
    }

    function press(a) {
        var n = labels.length
        if (a === "back") {
            root.setScreen("library")
        } else if (!inText) {
            if (a === "up")
                moveTo(Math.max(0, focusIdx - 1))
            else if (a === "down")
                moveTo(Math.min(n - 1, focusIdx + 1))
            else if (a === "right")
                moveTo(n)
            else if (a === "confirm")
                backend.pageAction(focusIdx)
        } else {
            if (a === "left")
                moveTo(0)
            else if (a === "down")
                scrollBy(3)
            else if (a === "up")
                scrollBy(-3)
            else if (a === "rb")
                scrollBy(12)
            else if (a === "lb")
                scrollBy(-12)
        }
    }

    onLabelsChanged: if (focusIdx > labels.length) focusIdx = labels.length

    Image {
        id: cover
        x: 120 * page.u
        y: 130 * page.u
        width: 512 * page.u
        height: width
        source: page.info.cover || ""
        sourceSize.width: 512
        sourceSize.height: 512
        mipmap: true
        smooth: true
        asynchronous: true
    }

    Item {
        id: actions
        x: cover.x
        y: cover.y + cover.height + 44 * page.u
        width: cover.width

        Rectangle {
            id: highlight
            visible: !page.inText
            width: actions.width
            height: 84 * page.u
            radius: 14 * page.u
            color: root.cAccent
            y: Math.min(page.focusIdx, Math.max(0, page.labels.length - 1)) * 100 * page.u
            Behavior on y {
                NumberAnimation { duration: 150; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
            }
        }

        Repeater {
            model: page.labels
            delegate: Rectangle {
                required property int index
                required property string modelData
                y: index * 100 * page.u
                width: actions.width
                height: 84 * page.u
                radius: 14 * page.u
                color: index === page.focusIdx && !page.inText ? "transparent" : root.cPanel
                Text {
                    anchors.centerIn: parent
                    text: parent.modelData
                    color: parent.index === page.focusIdx && !page.inText ? root.cBg : root.cFg
                    font.family: root.sans
                    font.pixelSize: 34 * page.u
                    font.bold: true
                }
            }
        }
    }

    Column {
        id: head
        x: cover.x + cover.width + 80 * page.u
        y: 120 * page.u
        width: parent.width - x - 120 * page.u
        spacing: 12 * page.u

        Text {
            width: parent.width
            text: page.info.name || ""
            color: root.cFg
            font.family: root.sans
            font.pixelSize: 48 * page.u
            font.bold: true
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            visible: text !== ""
            text: page.info.meta || ""
            color: root.cDim
            font.family: root.sans
            font.pixelSize: 32 * page.u
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            text: page.info.status || ""
            color: root.tone(page.info.tone)
            font.family: root.sans
            font.pixelSize: 32 * page.u
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
    }

    Item {
        id: textBox
        x: head.x - 24 * page.u
        y: head.y + head.height + 36 * page.u
        width: head.width + 48 * page.u
        height: lines.height + 40 * page.u

        Rectangle {
            anchors.fill: parent
            radius: 18 * page.u
            color: "transparent"
            border.color: root.cAccent
            border.width: 3 * page.u
            opacity: page.inText ? 1 : 0
            Behavior on opacity {
                NumberAnimation { duration: 150 }
            }
        }

        Item {
            id: lines
            x: 24 * page.u
            y: 20 * page.u
            width: parent.width - 48 * page.u
            // Whole lines only, so none is cut in half.
            height: Math.floor((page.height - textBox.y - 110 * page.u) / page.lineStep) * page.lineStep
            clip: true

            Text {
                id: body
                y: -page.scroll
                width: parent.width
                text: page.info.body || ""
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: root.cFg
                font.family: root.sans
                font.pixelSize: 32 * page.u
                lineHeightMode: Text.FixedHeight
                lineHeight: page.lineStep
                Behavior on y {
                    NumberAnimation { duration: 150; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("scroll", running) }
                }
            }
        }
    }
}
