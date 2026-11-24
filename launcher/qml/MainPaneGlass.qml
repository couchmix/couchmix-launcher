import QtQuick

// The content stays in place while the shared glass flexes around it.
RoomGlass {
    id: glass
    required property Item pane
    readonly property bool mainPage: pane !== null || root.screen === "home"
    readonly property real targetHeight: pane ? pane.height : 0
    readonly property bool resizing: resize.running
    property Item previousPane
    property bool wasMain: false

    property real bodyHeight: 0
    property real edgeInset: 0
    readonly property real verticalInset: 0.65 * edgeInset
    x: root.pageMargin - horizontalPadding + edgeInset
    y: root.pagePaneTop + verticalInset
    width: parent.width - 2 * x
    height: Math.max(0, bodyHeight - 2 * verticalInset)
    visible: height > 0 && root.screens

    function fit() {
        const switchPane = mainPage && wasMain && pane !== previousPane
        previousPane = pane
        wasMain = mainPage
        if (root.live && mainPage && (switchPane || resize.running)) {
            if (!switchPane && resize.running && travel.to === targetHeight) return
            resize.stop()
            travel.from = bodyHeight
            travel.to = targetHeight
            if (switchPane || Math.abs(bodyHeight - targetHeight) > 1) {
                // Expand outward on growth, pull inward on shrink. Start each
                // leg at the current inset if the user changes tabs mid-flight.
                flex.from = edgeInset
                flex.to = pane ? (targetHeight >= bodyHeight ? -24 : 24) * u : 0
                resize.start()
                return
            }
        }
        resize.stop()
        bodyHeight = targetHeight
        edgeInset = 0
    }

    // Pane selection and its delegates update together in one backend refresh.
    onPaneChanged: Qt.callLater(fit)
    onTargetHeightChanged: Qt.callLater(fit)
    onMainPageChanged: Qt.callLater(fit)
    Component.onCompleted: Qt.callLater(fit)
    Connections {
        target: root
        function onLiveChanged() { glass.fit() }
    }

    ParallelAnimation {
        id: resize
        onRunningChanged: backend.anim("paneResize", running)
        NumberAnimation {
            id: travel
            target: glass
            property: "bodyHeight"
            duration: glass.pane ? 480 : 210
            easing.type: glass.pane ? Easing.OutBack : Easing.OutCubic
            easing.overshoot: 1.75
        }
        SequentialAnimation {
            NumberAnimation {
                id: flex
                target: glass
                property: "edgeInset"
                duration: 130
                easing.type: Easing.InOutSine
            }
            NumberAnimation {
                target: glass
                property: "edgeInset"
                to: 0
                duration: glass.pane ? 350 : 80
                easing.type: Easing.OutBack
                easing.overshoot: 2.8
            }
        }
    }
    Component.onDestruction: if (resize.running) backend.anim("paneResize", false)
}
