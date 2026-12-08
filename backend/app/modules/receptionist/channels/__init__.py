"""Channels: the transports around the one conversation pipeline.

The interface is conversa.channels.base; the adapters (web.py, whatsapp.py)
and the service that ties them to the pipeline (service.py) live here,
because answering a guest is the receptionist module's job.
"""
