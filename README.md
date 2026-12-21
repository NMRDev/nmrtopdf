# nmrtopdf
Python3 scripts for embedding NMR spectra into PDF documents


## Running the scripts
Load the requirements.txt into MNova 17 Python packages installer in order to install PySide Qt6 modules.

## Available scripts

- embedder.py : creates JPEG figures with NMR original data embedded as metada
- reader.py : extracts NMR data from a PDF file which contains JPEG enhanced figure
- injecter.py : Loads a PDF containing non-enhanced JPEG figures, injects NMR data ino them and create a new PDF file

