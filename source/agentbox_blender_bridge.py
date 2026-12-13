"""Blender add-on transport: all networking and bpy work run in one main-thread timer.

Installed beside the existing add-on; keeps its asset and UI handlers intact.
No worker may register timers, execute bpy, or keep references to removed RNA.
"""
import json
import os
import socket
import time
import traceback

MAX_BYTES = 16 * 1024 * 1024


def install(server_class):
    import bpy

    # launch_blender starts each agent's Blender with its own port; the add-on's
    # auto-start would otherwise take the default 9876 of the first agent.
    original_init = server_class.__init__

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        forced = os.environ.get('AGENTBOX_BLENDER_PORT', '')
        if forced.isdigit() and 1 <= int(forced) <= 65535:
            self.port = int(forced)

    if not getattr(server_class, 'agentbox_port_override', False):
        server_class.__init__ = init
        server_class.agentbox_port_override = True

    def start(self):
        if self.running:
            return
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.socket.bind((self.host, self.port))
            self.socket.listen(16)
            self.socket.setblocking(False)
        except Exception:
            self.socket.close()
            self.socket = None
            raise
        self._ab_clients = {}
        self.running = True

        def tick():
            if not self.running:
                return None
            # One execution per timer tick, leaving time for Blender redraw/input.
            try:
                for _ in range(8):
                    try:
                        client, _address = self.socket.accept()
                    except BlockingIOError:
                        break
                    client.setblocking(False)
                    if len(self._ab_clients) >= 32:
                        client.close()
                    else:
                        self._ab_clients[client] = dict(buffer=b'', reply=None, began=time.monotonic())
                executed = False
                for client, state in list(self._ab_clients.items()):
                    try:
                        if time.monotonic() - state['began'] > 3600:
                            raise ConnectionError('Idle connection expired')
                        if state['reply'] is not None:
                            if state['reply']:
                                sent = client.send(state['reply'][:65536])
                                state['reply'] = state['reply'][sent:]
                            if not state['reply']:
                                client.close(); self._ab_clients.pop(client, None)
                            continue
                        if executed:
                            continue
                        chunk = client.recv(65536)
                        if not chunk:
                            raise ConnectionError('Client disconnected')
                        state['buffer'] += chunk
                        if len(state['buffer']) > MAX_BYTES:
                            raise ValueError('Command exceeds 16 MiB')
                        try:
                            command = json.loads(state['buffer'].decode('utf-8'))
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            continue
                        executed = True
                        state['buffer'] = b''
                        try:
                            response = self.execute_command(command)
                        except Exception:
                            response = {'status': 'error', 'message': traceback.format_exc()}
                        finally:
                            # Flush evaluated objects before UI redraw after removing/replacing models.
                            # Reacquire the view layer after a script loads another .blend file.
                            if bpy.context.view_layer:
                                bpy.context.view_layer.update()
                        state['reply'] = json.dumps(response).encode('utf-8')
                    except BlockingIOError:
                        pass
                    except Exception as error:
                        print('AgentBox bridge:', str(error))
                        client.close(); self._ab_clients.pop(client, None)
            except Exception:
                traceback.print_exc()
            return 0.03

        self._ab_tick = tick
        bpy.app.timers.register(tick, first_interval=0.03, persistent=True)
        print('AgentBox safe Blender bridge listening on', self.host, self.port)

    def stop(self):
        self.running = False
        timer = getattr(self, '_ab_tick', None)
        if timer and bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
        for client in getattr(self, '_ab_clients', {}):
            client.close()
        self._ab_clients = {}
        if self.socket:
            self.socket.close(); self.socket = None
        self.server_thread = None

    server_class.start = start
    server_class.stop = stop
    server_class.agentbox_safe_bridge = True
