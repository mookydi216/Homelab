package dev.homelab.phone

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.util.Range
import android.view.Surface

/**
 * Night-sight frames for the star matcher. Only the luminance plane is read, in a small buffer, and frames are handed
 * to StarMatch.findBlobs on a background thread; nothing is saved or sent anywhere. Camera2 from the platform, so no
 * new dependency and the release build stays offline-capable. Real-camera behaviour still needs an owner device pass.
 */
class StarCamera(private val ctx: Context) {
    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var reader: ImageReader? = null
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    /** Marks the open request that is still wanted; null after stop() or an error. */
    private var wanted: Any? = null
    /** Lens field of view (degrees) along the sensor's short side = the portrait width; 0 when unknown. */
    var fovShort = 0.0; private set
    /** Degrees the sensor image must be turned clockwise to be upright in portrait (usually 90). */
    var sensorOrientation = 90; private set

    /** False when there is no usable back camera. [onFrame] gets about one frame a second, on the camera thread. */
    fun start(night: Boolean, preview: android.view.TextureView? = null, onFrame: (ByteArray, Int, Int) -> Unit): Boolean =
        runCatching { open(night, preview, onFrame) }.getOrElse { wanted = null; stop(); false }

    @SuppressLint("MissingPermission")
    private fun open(night: Boolean, preview: android.view.TextureView?, onFrame: (ByteArray, Int, Int) -> Unit): Boolean {
        val cm = ctx.getSystemService(CameraManager::class.java) ?: return false
        val id = cm.cameraIdList.firstOrNull {
            runCatching { cm.getCameraCharacteristics(it)[CameraCharacteristics.LENS_FACING] == CameraCharacteristics.LENS_FACING_BACK }.getOrDefault(false)
        } ?: return false
        val chars = cm.getCameraCharacteristics(id)
        sensorOrientation = chars[CameraCharacteristics.SENSOR_ORIENTATION] ?: 90
        val focal = chars[CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS]?.firstOrNull()?.toDouble()
        val phys = chars[CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE]
        if (focal != null && focal > 0 && phys != null)
            fovShort = Math.toDegrees(2 * kotlin.math.atan(minOf(phys.width, phys.height) / (2 * focal)))
        val map = chars[CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP] ?: return false
        val sizes = map.getOutputSizes(ImageFormat.YUV_420_888).filter { it.width >= 480 && it.height >= 360 }
        // 4:3 like the sensor so the field of view applies to the whole frame
        val size = sizes.firstOrNull { it.width in 960..1600 && kotlin.math.abs(it.width * 3 - it.height * 4) < 8 }
            ?: sizes.firstOrNull { it.width in 960..1600 } ?: sizes.maxByOrNull { it.width } ?: return false
        val own = HandlerThread("astro-star-cam").also { it.start() }
        thread = own
        handler = Handler(own.looper)
        var lastFrameAt = 0L
        reader = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 3)
        reader?.setOnImageAvailableListener({ ir ->
            val img = runCatching { ir.acquireLatestImage() }.getOrNull() ?: return@setOnImageAvailableListener
            try {
                val t = System.currentTimeMillis()
                if (t - lastFrameAt < 900) return@setOnImageAvailableListener
                lastFrameAt = t
                val w = img.width; val h = img.height
                val plane = img.planes[0]
                val buf = plane.buffer.duplicate()
                val rs = plane.rowStride; val ps = plane.pixelStride
                val y = ByteArray(w * h)
                if (ps == 1) for (row in 0 until h) { buf.position(row * rs); buf.get(y, row * w, w) }
                else for (row in 0 until h) for (col in 0 until w) y[row * w + col] = buf.get(row * rs + col * ps)
                onFrame(y, w, h)
            } catch (_: Exception) { Unit } finally { img.close() }
        }, handler)
        val surface: Surface = reader!!.surface
        val previewSurface = preview?.surfaceTexture?.let { st -> st.setDefaultBufferSize(size.width, size.height); Surface(st) }
        val targets = listOfNotNull(surface, previewSurface)
        device = null
        val token = Any()
        wanted = token
        cm.openCamera(id, object : CameraDevice.StateCallback() {
            override fun onOpened(c: CameraDevice) {
                val late = synchronized(this@StarCamera) { if (wanted === token) { device = c; false } else true }
                if (late) { c.close(); own.quitSafely(); return }
                @Suppress("DEPRECATION")
                runCatching { c.createCaptureSession(targets, object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(s: CameraCaptureSession) {
                        session = s
                        val b = runCatching { c.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW) }.getOrNull()?.apply {
                            targets.forEach { addTarget(it) }
                            if (night) {
                                runCatching { set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF) }
                                runCatching { set(CaptureRequest.SENSOR_EXPOSURE_TIME, 100_000_000L) }
                                runCatching { set(CaptureRequest.SENSOR_SENSITIVITY, 1600) }
                            } else {
                                runCatching { set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON) }
                                runCatching { set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(7, 15)) }
                            }
                        } ?: return   // closed meanwhile
                        runCatching { s.setRepeatingRequest(b.build(), null, handler) }
                    }
                    override fun onConfigureFailed(s: CameraCaptureSession) { session = null }
                }, handler) }
            }
            override fun onDisconnected(c: CameraDevice) = gone(c)
            override fun onError(c: CameraDevice, error: Int) = gone(c)
            private fun gone(c: CameraDevice) {
                c.close()
                synchronized(this@StarCamera) { if (wanted === token) { wanted = null; device = null } }
                own.quitSafely()
            }
        }, handler)
        return true
    }

    @Synchronized
    fun stop() {
        val stillOpening = wanted != null && device == null   // onOpened then closes the camera and ends the thread
        wanted = null
        runCatching { session?.close() }; session = null
        runCatching { device?.close() }; device = null
        runCatching { reader?.close() }; reader = null
        if (!stillOpening) runCatching { thread?.quitSafely() }
        thread = null
        handler = null
    }
}
