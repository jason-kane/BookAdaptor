FROM mambaorg/micromamba:2.3.3
USER root
RUN usermod -u 1000 mambauser && groupmod -g 1000 mambauser && chown -R 1000:1000 /home/mambauser /opt/conda
USER 1000:1000
RUN micromamba install -y -n base -c conda-forge python=3.11 montreal-forced-aligner=3.3.9 ffmpeg && micromamba clean --all --yes
ARG MAMBA_DOCKERFILE_ACTIVATE=1
RUN python -m pip install faster-whisper==1.2.1 redis==6.4.0
WORKDIR /app
CMD ["python", "source_audio_worker.py"]
