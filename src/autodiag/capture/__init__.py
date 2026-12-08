"""Capture: everything that reads the car (scan, logs, live view, module reads, leak hunt) and saves what it read
into the vehicle folder. Every byte to the car goes through adapter.session, which checks the guard first."""
