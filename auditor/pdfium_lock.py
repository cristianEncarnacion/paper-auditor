"""
PDFium (pypdfium2) is not thread-safe, and papers are reviewed in parallel threads.
Every use of pypdfium2 in the package must hold this lock, or the process can crash
with a native memory error.

@author Cristian Encarnacion
"""
import threading

PDFIUM_LOCK = threading.RLock()
