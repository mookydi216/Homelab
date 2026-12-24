// Room node (task F1): listens for a wake word, records a question, sends it to Homelab, plays the spoken answer.
// UNTESTED SKELETON - needs the board. Fill WIFI_*, HOMELAB_*, and add ESP-SR WakeNet (or microWakeWord) in wakeWordHeard().
#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <driver/i2s.h>

static const char *WIFI_SSID = "YOUR_WIFI";
static const char *WIFI_PASS = "YOUR_PASSWORD";
static const char *HOMELAB_URL = "http://192.168.1.50:8791/lan/voice/audio";   // existing endpoint, see handoff
static const char *DEVICE_KEY = "KEY_FROM_POST_/v1/assistant/devices";

// INMP441 microphone (I2S port 0) and MAX98357A amplifier (I2S port 1)
#define MIC_WS 4
#define MIC_SCK 5
#define MIC_SD 6
#define SPK_BCLK 15
#define SPK_LRC 16
#define SPK_DIN 7
static const int RATE = 16000;
static const int MAX_SECONDS = 6;

static void setupI2S() {
  i2s_config_t mic = {.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX), .sample_rate = RATE, .bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT,
                      .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT, .communication_format = I2S_COMM_FORMAT_STAND_I2S, .intr_alloc_flags = 0,
                      .dma_buf_count = 8, .dma_buf_len = 256, .use_apll = false};
  i2s_pin_config_t micPins = {.mck_io_num = I2S_PIN_NO_CHANGE, .bck_io_num = MIC_SCK, .ws_io_num = MIC_WS, .data_out_num = I2S_PIN_NO_CHANGE, .data_in_num = MIC_SD};
  i2s_driver_install(I2S_NUM_0, &mic, 0, nullptr);
  i2s_set_pin(I2S_NUM_0, &micPins);
  i2s_config_t spk = {.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX), .sample_rate = 22050, .bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT,
                      .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT, .communication_format = I2S_COMM_FORMAT_STAND_I2S, .intr_alloc_flags = 0,
                      .dma_buf_count = 8, .dma_buf_len = 256, .use_apll = false, .tx_desc_auto_clear = true};
  i2s_pin_config_t spkPins = {.mck_io_num = I2S_PIN_NO_CHANGE, .bck_io_num = SPK_BCLK, .ws_io_num = SPK_LRC, .data_out_num = SPK_DIN, .data_in_num = I2S_PIN_NO_CHANGE};
  i2s_driver_install(I2S_NUM_1, &spk, 0, nullptr);
  i2s_set_pin(I2S_NUM_1, &spkPins);
}

// TODO(F1): replace with ESP-SR WakeNet ("Hi ESP"/custom word) or microWakeWord running on the I2S samples.
static bool wakeWordHeard() { return digitalRead(0) == LOW; }   // until then: press the BOOT button

static size_t recordQuestion(int16_t *out, size_t maxSamples) {
  size_t n = 0; int32_t buf[256]; size_t got;
  while (n < maxSamples) {
    i2s_read(I2S_NUM_0, buf, sizeof(buf), &got, portMAX_DELAY);
    for (size_t i = 0; i < got / 4 && n < maxSamples; i++) out[n++] = (int16_t)(buf[i] >> 14);
  }
  return n;
}

static void sendAndPlay(const int16_t *pcm, size_t samples) {
  HTTPClient http;
  http.begin(HOMELAB_URL);
  http.addHeader("Content-Type", "audio/pcm;rate=16000");
  http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.POST((uint8_t *)pcm, samples * 2);
  if (code == 200) {                        // the reply is spoken audio (server TTS: Piper) as 22.05 kHz 16-bit mono
    WiFiClient *s = http.getStreamPtr(); uint8_t chunk[1024]; size_t w;
    while (http.connected() && (s->available() || s->connected())) {
      int r = s->readBytes(chunk, sizeof(chunk)); if (r <= 0) break;
      i2s_write(I2S_NUM_1, chunk, r, &w, portMAX_DELAY);
    }
  }
  http.end();
}

void setup() {
  Serial.begin(115200); pinMode(0, INPUT_PULLUP);
  WiFi.begin(WIFI_SSID, WIFI_PASS); while (WiFi.status() != WL_CONNECTED) delay(300);
  setupI2S();
}

void loop() {
  if (!wakeWordHeard()) { delay(20); return; }
  size_t maxN = RATE * MAX_SECONDS;
  int16_t *pcm = (int16_t *)ps_malloc(maxN * 2); if (!pcm) return;
  size_t n = recordQuestion(pcm, maxN);
  sendAndPlay(pcm, n);
  free(pcm);
}
