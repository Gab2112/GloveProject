"""Elaborazione del segnale e rilevamento della variazione rispetto al riposo.

Include :class:`PassThroughFilter` e :class:`MovingAverageFilter` innestabili
nella catena :class:`SignalProcessor`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from config import (
    DEFAULT_FULL_SCALE_V,
    DEFAULT_MOVING_AVG_WINDOW,
    DEFAULT_THRESHOLD_V,
    NUM_SENSORS,
)


# --------------------------------------------------------------------------- #
# Filtri
# --------------------------------------------------------------------------- #
class BaseFilter(ABC):
    """Interfaccia comune per qualsiasi filtro multicanale."""

    @abstractmethod
    def process(self, values: np.ndarray, timestamp: float) -> np.ndarray:
        """Elabora un campione multicanale e restituisce il risultato."""

    @abstractmethod
    def reset(self) -> None:
        """Azzera lo stato interno del filtro (es. alla riconnessione)."""


class PassThroughFilter(BaseFilter):
    """Filtro identità: restituisce il dato grezzo invariato."""

    def process(self, values: np.ndarray, timestamp: float) -> np.ndarray:
        return np.asarray(values, dtype=np.float64).copy()

    def reset(self) -> None:
        # Filtro senza stato: non c'è nulla da azzerare.
        return None


class MovingAverageFilter(BaseFilter):
    """Media mobile semplice indipendente per ciascun canale."""

    def __init__(
        self,
        window_size: int = DEFAULT_MOVING_AVG_WINDOW,
        num_channels: int = NUM_SENSORS,
    ) -> None:
        if window_size < 1:
            raise ValueError("La finestra della media mobile deve essere >= 1")
        if num_channels < 1:
            raise ValueError("Il numero di canali deve essere >= 1")
        self._window_size = int(window_size)
        self._num_channels = int(num_channels)
        self._buffer = np.zeros(
            (self._window_size, self._num_channels), dtype=np.float64
        )
        self._write_idx = 0
        self._count = 0

    @property
    def window_size(self) -> int:
        """Numero di campioni su cui calcolare la media mobile."""
        return self._window_size

    @window_size.setter
    def window_size(self, value: int) -> None:
        new_size = max(int(value), 1)
        if new_size == self._window_size:
            return
        ordered = self._ordered_samples()
        kept = ordered[-new_size:] if ordered.shape[0] > new_size else ordered
        self._window_size = new_size
        self._buffer = np.zeros((new_size, self._num_channels), dtype=np.float64)
        self._count = int(kept.shape[0])
        if self._count > 0:
            self._buffer[: self._count, :] = kept
        self._write_idx = self._count % new_size

    def _ordered_samples(self) -> np.ndarray:
        if self._count == 0:
            return self._buffer[:0]
        if self._count < self._window_size:
            return self._buffer[: self._count]
        idx = self._write_idx
        return np.concatenate((self._buffer[idx:], self._buffer[:idx]), axis=0)

    def process(self, values: np.ndarray, timestamp: float) -> np.ndarray:
        arr = np.asarray(values, dtype=np.float64)
        if arr.shape != (self._num_channels,):
            raise ValueError(
                f"Campione con forma {arr.shape}, attesa ({self._num_channels},)"
            )
        self._buffer[self._write_idx, :] = arr
        self._write_idx = (self._write_idx + 1) % self._window_size
        self._count = min(self._count + 1, self._window_size)
        if self._window_size == 1:
            return arr.copy()
        return self._buffer[: self._count, :].mean(axis=0)

    def reset(self) -> None:
        """Azzera lo storico dei campioni nella finestra."""
        self._buffer.fill(0.0)
        self._write_idx = 0
        self._count = 0


class SignalProcessor:
    """Catena di filtri applicata in sequenza a ogni campione.

    Di default contiene solo un :class:`PassThroughFilter`, quindi l'uscita
    coincide esattamente con il segnale grezzo ricevuto da Arduino.
    """

    def __init__(self, filters: Sequence[BaseFilter] | None = None) -> None:
        self._filters: list[BaseFilter] = (
            list(filters) if filters else [PassThroughFilter()]
        )

    @property
    def filters(self) -> tuple[BaseFilter, ...]:
        """Filtri attualmente in catena (sola lettura)."""
        return tuple(self._filters)

    def add_filter(self, flt: BaseFilter) -> None:
        """Aggiunge un filtro in coda alla catena."""
        self._filters.append(flt)

    def clear_filters(self) -> None:
        """Ripristina la configurazione pass-through."""
        self._filters = [PassThroughFilter()]

    def reset(self) -> None:
        """Azzera lo stato di tutti i filtri."""
        for flt in self._filters:
            flt.reset()

    def process(self, values: np.ndarray, timestamp: float) -> np.ndarray:
        """Applica la catena di filtri al campione."""
        out = np.asarray(values, dtype=np.float64)
        for flt in self._filters:
            out = flt.process(out, timestamp)
        return out


# --------------------------------------------------------------------------- #
# Rilevamento variazione
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ChangeState:
    """Risultato del confronto con la baseline per tutti i canali."""

    deltas: np.ndarray        # valore - baseline [V], con segno
    active: np.ndarray        # bool: |delta| >= soglia
    intensities: np.ndarray   # 0..1: |delta| / fondo scala (saturato)


class ChangeDetector:
    """Rileva variazioni di tensione (cali e aumenti) rispetto al riposo."""

    def __init__(
        self,
        num_channels: int = NUM_SENSORS,
        threshold: float = DEFAULT_THRESHOLD_V,
        full_scale: float = DEFAULT_FULL_SCALE_V,
    ) -> None:
        self._num_channels = num_channels
        self._baseline = np.full(num_channels, np.nan, dtype=np.float64)
        self.threshold = threshold
        self.full_scale = full_scale

    # -- proprietà ------------------------------------------------------ #
    @property
    def baseline(self) -> np.ndarray | None:
        """Copia della baseline corrente (``None`` se nessun canale è impostato).

        I singoli canali privi di baseline contengono ``NaN``.
        """
        return None if not self.has_baseline else self._baseline.copy()

    @property
    def has_baseline(self) -> bool:
        """``True`` se almeno un canale ha una baseline impostata."""
        return bool(np.any(~np.isnan(self._baseline)))

    @property
    def threshold(self) -> float:
        """Variazione minima |Δ| per attivare un canale, in Volt."""
        return self._threshold

    @threshold.setter
    def threshold(self, value: float) -> None:
        self._threshold = max(float(value), 1e-6)

    @property
    def full_scale(self) -> float:
        """|Δ| [V] corrispondente all'intensità colore massima."""
        return self._full_scale

    @full_scale.setter
    def full_scale(self, value: float) -> None:
        self._full_scale = max(float(value), 1e-6)

    # -- operazioni ----------------------------------------------------- #
    def _validate_channel(self, index: int) -> None:
        if not 0 <= index < self._num_channels:
            raise IndexError(
                f"Indice canale {index} fuori range (0..{self._num_channels - 1})"
            )

    def has_channel_baseline(self, index: int) -> bool:
        """``True`` se il canale ``index`` ha una baseline impostata."""
        self._validate_channel(index)
        return bool(not np.isnan(self._baseline[index]))

    def get_channel_baseline(self, index: int) -> float | None:
        """Restituisce la baseline del canale ``index`` o ``None``."""
        self._validate_channel(index)
        val = float(self._baseline[index])
        return None if np.isnan(val) else val

    def set_baseline(self, values: np.ndarray) -> None:
        """Salva ``values`` come condizione di riposo per tutti i canali."""
        arr = np.asarray(values, dtype=np.float64)
        if arr.shape != (self._num_channels,):
            raise ValueError(
                f"Baseline con forma {arr.shape}, attesa ({self._num_channels},)"
            )
        self._baseline = arr.copy()

    def set_channel_baseline(self, index: int, value: float | None) -> None:
        """Imposta o rimuove la baseline per il singolo canale ``index``."""
        self._validate_channel(index)
        self._baseline[index] = (
            np.nan if value is None or np.isnan(value) else float(value)
        )

    def clear_baseline(self) -> None:
        """Rimuove la baseline di tutti i canali."""
        self._baseline.fill(np.nan)

    def clear_channel_baseline(self, index: int) -> None:
        """Rimuove la baseline del singolo canale ``index``."""
        self.set_channel_baseline(index, None)

    def evaluate(self, values: np.ndarray) -> ChangeState:
        """Calcola delta, stato attivo e intensità per ogni canale."""
        arr = np.asarray(values, dtype=np.float64)
        if arr.shape != (self._num_channels,):
            raise ValueError(
                f"Campione con forma {arr.shape}, attesa ({self._num_channels},)"
            )
        valid = ~np.isnan(self._baseline)
        deltas = np.zeros(self._num_channels, dtype=np.float64)
        deltas[valid] = arr[valid] - self._baseline[valid]
        # Si usa il valore assoluto: sia i cali sia gli aumenti di tensione
        # attivano il dito (il colore, verde o rosso, dipende dal segno).
        magnitude = np.abs(deltas)
        active = np.zeros(self._num_channels, dtype=bool)
        # Piccola tolleranza per evitare problemi di arrotondamento float
        # (i dati arrivano quantizzati a 0.01 V).
        active[valid] = magnitude[valid] >= (self._threshold - 1e-9)
        intensities = np.zeros(self._num_channels, dtype=np.float64)
        intensities[valid] = np.clip(magnitude[valid] / self._full_scale, 0.0, 1.0)
        return ChangeState(deltas=deltas, active=active, intensities=intensities)
