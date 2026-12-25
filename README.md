# HotRC HT-10A / CT-10A DSC PPM → vJoy

Lekki skrypt w Pythonie, który zamienia sygnał **PPM** z portu **DSC** (jack 3,5 mm) aparatury **HotRC HT-10A / CT-10A** bezpośrednio na wirtualny kontroler **`vJoy Device 1`** w Windows — bez starego SmartPropoPlus.

## Dlaczego powstał?
HotRC 10A wysyła bardzo czysty sygnał 8 kanałów (50 Hz), ale przerwę synchronizacji dzieli na dwie połówki (`~3.3 ms` LOW + `~3.3 ms` HIGH, razem `~6.6 ms`). Stary SmartPropoPlus (4.1.0.4) często gubi wtedy ramki i pokazuje `0 Channels`. Ten skrypt dekoduje **zbocza opadające** z interpolacją sub-próbkową i działa stabilnie na Windows 10/11.

## Wymagania
- Windows 10/11 (64-bit)
- Zainstalowany **vJoy** (64-bit, `C:\Program Files\vJoy\x64\vJoyInterface.dll`)
- Python 3.10+ oraz pakiety:
  ```bash
  pip install -r requirements.txt
  ```

## Ustawienie audio w Windows
1. Podepnij kabel jack–jack (stereo TRS) z portu **DSC** aparatury do **niebieskiego wejścia liniowego (Line-In)** w PC (lub wejścia mikrofonowego).
2. `Win + R` → `mmsys.cpl` → zakładka **Nagrywanie** → **Wejście liniowe** → **Właściwości**:
   - **Zaawansowane:** `2-kanałowe, 16-bitowe, 44100 Hz` (lub `48000 Hz`) oraz **odznacz** *Włącz ulepszenia audio*.
   - **Poziomy:** ok. `50–60` (dla portu mikrofonowego wyłącz podbicie `+dB`).

## Uruchomienie
1. Uruchom dwuklikiem `start_ppm_vjoy.bat` (lub `python ppm_to_vjoy.py`).
2. Sprawdź działanie w `Win + R` → `joy.cpl` → **vJoy Device**.
3. W symulatorze FPV (np. Liftoff, Uncrashed, Velocidrone, FPV Freerider) wybierz **vJoy Device** i wykonaj kalibrację drążków.

## Mapowanie kanałów
| Kanał PPM | Oś vJoy | Dodatkowe |
|-----------|---------|-----------|
| CH1 | X | — |
| CH2 | Y | — |
| CH3 | Z | — |
| CH4 | Rx | — |
| CH5 | Ry | Button 1 (> 1600 µs) |
| CH6 | Rz | Button 2 (> 1600 µs) |
| CH7 | SL0 | Button 3 (> 1600 µs) |
| CH8 | SL1 | Button 4 (> 1600 µs) |
