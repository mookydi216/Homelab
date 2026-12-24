package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Pure state and address handling for the Nikon page (no camera, no Android runtime needed). */
class CameraUiTest {
    @Test fun addressFieldKeepsOnlyTheHost() {
        assertEquals("192.168.1.1", cameraHost("  ptpip://192.168.1.1:15740/  "))
        assertEquals("camera.local", cameraHost("http://camera.local:15740?from=phone"))
        assertEquals("192.168.1.1", cameraHost("192.168.1.1"))
        assertEquals("[fe80::1]", cameraHost("[fe80::1]:15740"))
    }

    @Test fun emptyAddressUsesTheCameraDefault() {
        assertEquals(CAMERA_DEFAULT_HOST, cameraHost(null))
        assertEquals(CAMERA_DEFAULT_HOST, cameraHost("   "))
        assertEquals(CAMERA_DEFAULT_HOST, cameraHost("ptpip://"))
    }

    @Test fun endpointShowsTheOnePtpPort() {
        assertEquals("ptpip://192.168.1.1:15740", cameraEndpoint("192.168.1.1"))
        assertEquals("ptpip://192.168.1.1:15740", cameraEndpoint("192.168.1.1:15740"))
        assertEquals(CAMERA_PORT, 15740)
    }

    @Test fun cameraSubnetDoesNotMatchTheHomeRouter() {
        assertTrue(sameCameraSubnet("192.168.1.1", "192.168.1.254"))
        assertTrue(!sameCameraSubnet("192.168.1.1", "192.168.0.1"))
        assertTrue(!sameCameraSubnet("192.168.1.1", null))
        assertTrue(!sameCameraSubnet("camera.local", "192.168.1.1"))
    }

    @Test fun stagesFollowConnectionAndLiveState() {
        assertEquals(CameraStage.JOIN, cameraStage(false, live = true, hasFrame = true))
        assertEquals(CameraStage.READY, cameraStage(true, live = false, hasFrame = false))
        assertEquals(CameraStage.WAITING, cameraStage(true, live = true, hasFrame = false))
        assertEquals(CameraStage.LIVE, cameraStage(true, live = true, hasFrame = true))
    }

    @Test fun placeholderTellsTheOwnerWhatToDo() {
        assertTrue(cameraPlaceholder(CameraStage.JOIN).contains("Join"))
        assertTrue(cameraPlaceholder(CameraStage.READY).contains("Start live view"))
        assertTrue(cameraPlaceholder(CameraStage.WAITING).contains("Waiting"))
        assertEquals("", cameraPlaceholder(CameraStage.LIVE))
    }

    @Test fun lastShotNeverShowsANullOrBlankName() {
        assertEquals("No shot yet", lastShotLabel(null))
        assertEquals("DSC_0007.JPG", lastShotLabel(NikonCamera.Photo(7, "DSC_0007.JPG", 1L, true)))
        assertEquals("picture", lastShotLabel(NikonCamera.Photo(8, "  ", 1L, false)))
    }

    @Test fun repliesAreExplainedInPlainEnglish() {
        assertEquals("OK", cameraReply(0x2001))
        assertEquals("the camera does not support this command", cameraReply(0x2005))
        assertTrue(cameraReply(0xA00B).contains("not ready"))
        assertTrue(cameraReply(0x2012).contains("0x2012"))
    }

    @Test fun sequenceSettingsAreBounded() {
        assertEquals(SequenceSettings(12, 30L, 5L), sequenceSettings("", "", ""))
        assertEquals(SequenceSettings(12, 30L, 5L), sequenceSettings("abc", "x", "y"))
        assertEquals(SequenceSettings(1, 1L, 0L), sequenceSettings("0", "0", "-1"))
        assertEquals(SequenceSettings(999, 86_400L, 3_600L), sequenceSettings("5000", "999999", "99999"))
    }
}
