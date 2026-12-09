"""Explicit test-process guard, activated only via the acceptance command PYTHONPATH.
Inherited by Python child processes. Never imported by normal application startup.
"""
import socket

def denied(*args, **kwargs):
    raise RuntimeError('offline acceptance forbids network connections')

socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.create_connection = denied
