"""How much the decode waited on paging, phase by phase (VAE load, video decode, postprocess, saves).

Sampling records the host and this process's counters at every step; decoding had one number for all its phases, so
a slow decode could not be told apart into the card, the disk and the page file. Each phase closes with this process's
counter deltas (CPU, bytes read and written, page faults where the platform counts them), the host's paging rates
over the phase (host_pressure: hard faults, page-file or swap reads) and the memory left. Readings only: nothing here
changes the decode, and a reading that fails is left out.
"""
import time

PHASES_KEPT = 16
PRESSURE = ('hard_faults_per_second', 'swap_in_per_second', 'standby_bytes', 'modified_bytes', 'memory_pressure_avg10')
MEMORY = ('physical_available_bytes', 'commit_available_bytes', 'available_bytes')


class DecodePaging:
    def __init__(self):
        self.rows = []
        self.name = self.counters = self.tick = None

    def mark(self, name):
        """Close the current phase and open `name` (None closes the last one)."""
        try:
            from .host_pressure import sample
            from .sampling_memory import SamplingMemory
            now = time.perf_counter()
            counters = SamplingMemory.process_counters()
            pressure = sample()   # also starts the host rates of the next phase
            if self.name is not None and len(self.rows) < PHASES_KEPT:
                row = dict(phase=self.name, seconds=now - self.tick,
                           process_delta={key: value - self.counters[key] for key, value in counters.items()
                                          if key in self.counters and value >= self.counters[key]})
                row.update({key: pressure[key] for key in PRESSURE if type(pressure.get(key)) in (int, float)})
                try:
                    from .system import system_memory
                    memory = system_memory()
                    row.update({key: memory[key] for key in MEMORY if type(memory.get(key)) is int})
                except Exception:   # noqa: BLE001 - a reading never stops a decode
                    pass
                self.rows.append(row)
            self.name, self.counters, self.tick = name, counters, now
        except Exception:   # noqa: BLE001
            self.name = None
