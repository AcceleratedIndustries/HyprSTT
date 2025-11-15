"""
TUI-enhanced controller for HyprSTT
Integrates the Textual TUI with the WhisperSTTController
"""
import os
import sys
import threading
import signal
import logging
from typing import Optional

from .main import WhisperSTTController
from .tui import HyprSTTTUI
from .utils import setup_logger

# Disable console logging for TUI mode to prevent interfering with Textual rendering
logger = setup_logger("hyprstt.tui_controller", console=False)


class TUIWhisperSTTController(WhisperSTTController):
    """
    Extended controller with TUI support
    """

    def __init__(self, config_path: Optional[str] = None):
        """
        Initialize the TUI controller

        Args:
            config_path: Path to configuration file
        """
        # Disable console logging for all HyprSTT loggers to prevent TUI interference
        self._disable_console_logging()

        # Initialize without Qt app (TUI will handle the UI)
        super().__init__(config_path=config_path, qt_app=None)
        self.tui_app = None
        self._original_process_audio = None

    def _disable_console_logging(self):
        """Disable console logging for all loggers to prevent TUI interference"""
        # Get all existing loggers that start with 'hyprstt'
        for logger_name in list(logging.Logger.manager.loggerDict.keys()):
            if logger_name.startswith('hyprstt'):
                log = logging.getLogger(logger_name)
                # Remove console handlers, keep file handlers
                for handler in log.handlers[:]:
                    if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                        log.removeHandler(handler)

    def _on_transcription_complete(self, text: str):
        """
        Callback when transcription completes

        Args:
            text: Transcribed text
        """
        if self.tui_app:
            # Update TUI with new transcription
            self.tui_app.call_from_thread(
                self.tui_app.on_transcription_complete,
                text
            )

    def _process_audio(self, audio_data, sample_rate, transcription_id=None):
        """
        Override to hook into transcription completion

        Args:
            audio_data: Audio data to process
            sample_rate: Sample rate of the audio data
            transcription_id: Optional ID for tracking this transcription
        """
        # Call parent implementation
        super()._process_audio(audio_data, sample_rate, transcription_id)

        # If we successfully transcribed, get the text and notify TUI
        # We can check the logs or add a callback mechanism
        # For now, we'll use a simple approach: check if text was injected

    def run_with_tui(self):
        """Run the controller with TUI interface"""
        if not self.initialized:
            logger.error("System not initialized")
            return False

        logger.info("Starting HyprSTT with TUI interface")

        # Write PID file for toggle script
        pid_file = os.path.expanduser("~/.local/share/hyprstt/hyprstt.pid")
        os.makedirs(os.path.dirname(pid_file), exist_ok=True)
        with open(pid_file, 'w') as f:
            f.write(str(os.getpid()))
        logger.info(f"Wrote PID {os.getpid()} to {pid_file}")

        # Create TUI app
        self.tui_app = HyprSTTTUI(controller=self)

        # Set up signal handlers for graceful shutdown
        def signal_handler(sig, frame):
            logger.info("Shutdown signal received")
            # Clean up PID file
            try:
                if os.path.exists(pid_file):
                    os.remove(pid_file)
            except Exception as e:
                logger.warning(f"Failed to remove PID file: {e}")
            self.cleanup()
            if self.tui_app:
                self.tui_app.exit()
            sys.exit(0)

        def toggle_handler(sig, frame):
            logger.info("Toggle signal (SIGUSR1) received from external script")
            # Signal handlers run in the main thread, so we can call directly
            # Use action_toggle_recording from TUI if available, otherwise call controller directly
            if self.tui_app and self.tui_app.is_running:
                # Post a message to the app's message queue (thread-safe)
                try:
                    self.tui_app.action_toggle_recording()
                except Exception as e:
                    logger.error(f"Failed to trigger toggle via TUI: {e}")
                    self._toggle_recording()
            else:
                # Fallback if TUI isn't running yet
                self._toggle_recording()

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
        signal.signal(signal.SIGUSR1, toggle_handler)

        # Monkey-patch _process_audio to capture transcriptions
        original_process_audio = super()._process_audio

        def wrapped_process_audio(audio_data, sample_rate, transcription_id=None):
            # Import here to avoid circular dependency
            from .whisper_processor import WhisperProcessor

            try:
                # Get focused window before processing starts (optional for non-Hyprland compositors)
                from .hyprland_manager import HyprlandManager
                window_info = HyprlandManager.get_focused_window()

                # Transcribe audio
                logger.info(f"Transcribing audio...")
                transcribed_text = self.whisper_processor.transcribe_audio(audio_data, sample_rate=sample_rate)

                if transcribed_text:
                    # Notify TUI
                    self._on_transcription_complete(transcribed_text)

                    # Log the transcribed text
                    logger.info(f"Transcribed text: {transcribed_text}")

                    # Copy text to clipboard and show notification
                    logger.info(f"Copying transcribed text to clipboard")
                    self.text_injector.inject_text(transcribed_text, delay=0.1)

                    # Show notification if enabled
                    if self.config["ui"]["notifications"]:
                        from .utils import create_notification
                        preview = (transcribed_text[:40] + "...") if len(transcribed_text) > 40 else transcribed_text
                        create_notification(
                            "HyprSTT",
                            f"Transcribed: {preview}",
                            timeout=self.config["ui"]["notification_timeout"] * 2
                        )
                else:
                    logger.error("Transcription failed or returned empty text")
                    if self.config["ui"]["notifications"]:
                        from .utils import create_notification
                        create_notification(
                            "HyprSTT",
                            "Transcription failed or no speech detected",
                            timeout=self.config["ui"]["notification_timeout"]
                        )

            except Exception as e:
                logger.error(f"Error processing audio: {e}")
                if self.config["ui"]["notifications"]:
                    from .utils import create_notification
                    create_notification(
                        "HyprSTT",
                        f"Error processing audio: {str(e)}",
                        timeout=self.config["ui"]["notification_timeout"]
                    )

        self._process_audio = wrapped_process_audio

        try:
            # Run TUI (this blocks until the app exits)
            return self.tui_app.run() is None  # Textual's run() returns None on success
        except Exception as e:
            logger.error(f"Error running TUI: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False
        finally:
            # Clean up PID file
            try:
                if os.path.exists(pid_file):
                    os.remove(pid_file)
                    logger.info("Removed PID file")
            except Exception as e:
                logger.warning(f"Failed to remove PID file: {e}")
            self.cleanup()


def main():
    """Main entry point for TUI mode"""
    controller = TUIWhisperSTTController()

    # Run with TUI
    success = controller.run_with_tui()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
