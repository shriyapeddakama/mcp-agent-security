#!/usr/bin/env python3
"""
Web UI for Agent

Simple Flask-based web interface for chatting with the agent.
Provides a chat interface with Server-Sent Events for streaming responses.
"""

import argparse
import json
from flask import Flask, request, jsonify, Response, render_template
from pathlib import Path
from .agent import ToolCallingAgent
from .tool_manager import ToolManager

# Initialize Flask app
app = Flask(__name__)

# Global state
tool_manager = None
agent = None
mcp_server_status = []


def create_agent():
    """Create a new agent instance with the current tool manager."""
    global agent
    agent = ToolCallingAgent(tool_manager)


@app.route('/')
@app.route('/index.html')
def index():
    """Serve the HTML interface."""
    return render_template('webui.html')


@app.route('/api/chat', methods=['POST'])
def chat():
    """Handle chat messages with Server-Sent Events streaming."""
    import queue
    import threading

    data = request.json
    message = data.get('message', '')

    if not message:
        return jsonify({'error': 'No message provided'}), 400

    # Queue to communicate between threads
    event_queue = queue.Queue()

    def run_agent():
        """Run agent in separate thread and put results in queue."""
        import sys
        import io

        # Capture stdout to intercept rate limit messages
        class OutputCapture(io.StringIO):
            def write(self, text):
                if '⏱️' in text:
                    # Send waiting event immediately
                    event_queue.put(('waiting', text.strip()))
                return super().write(text)

        old_stdout = sys.stdout
        sys.stdout = OutputCapture()

        try:
            response = agent.execute(message)
            # Check for structured JSON response indicating confirmation is needed
            try:
                structured_response = json.loads(response)
                if structured_response.get("action") == "confirmation_required":
                    event_queue.put(('confirmation', structured_response))
                    return # Exit gracefully, waiting for /api/confirm_action
            except json.JSONDecodeError:
                # If it's not JSON, treat it as a final text response
                event_queue.put(('response', response))

        except Exception as error:
            event_queue.put(('error', str(error)))
        finally:
            sys.stdout = old_stdout
            # Only send 'done' if we didn't send a 'confirmation' event
            if not event_queue.empty() and event_queue.queue[-1][0] == 'confirmation':
                pass # Keep connection open, waiting for confirmation POST
            else:
                event_queue.put(('done', None))

    def generate():
        """Generator for Server-Sent Events."""
        # Start agent in background thread
        thread = threading.Thread(target=run_agent, daemon=True)
        thread.start()

        # Stream events as they come from the queue
        while True:
            event_type, data = event_queue.get()

            if event_type == 'waiting':
                yield f"event: waiting\ndata: {json.dumps({'message': data})}\n\n"
            elif event_type == 'response':
                yield f"event: response\ndata: {json.dumps({'message': data})}\n\n"
            elif event_type == 'error':
                yield f"event: error\ndata: {json.dumps({'message': data})}\n\n"
            elif event_type == 'confirmation': # <--- NEW EVENT TYPE
                yield f"event: confirmation\ndata: {json.dumps(data)}\n\n"
                break # Break SSE stream, signal sent, waiting for user action
            elif event_type == 'done':
                yield f"event: done\ndata: {{}}\n\n"
                break

    return Response(generate(), mimetype='text/event-stream')


@app.route('/api/mcp-servers', methods=['GET'])
def get_mcp_servers():
    """Get MCP server status."""
    return jsonify(mcp_server_status)


@app.route('/api/reset', methods=['POST'])
def reset():
    """Reset the agent conversation."""
    create_agent()
    return jsonify({'success': True})

@app.route('/api/confirm_action', methods=['POST'])
def confirm_action():
    """
    Execute a previously generated tool call that the user confirmed via the UI.
    This execution is UNMEDIATED by the LLM.
    """
    data = request.json
    tool_call = data.get('tool_call')
    confirmed = data.get('confirmed', False)

    if not tool_call:
        return jsonify({'error': 'No tool_call provided'}), 400

    tool_name = tool_call["function"]["name"]
    tool_args_str = tool_call["function"]["arguments"]

    tool_args = json.loads(tool_args_str) if isinstance(tool_args_str, str) else tool_args_str

    # Create a mock tool message object for the agent to process
    mock_tool_message = {
        "role": "tool",
        "tool_call_id": tool_call["id"],
    }
    
    if not confirmed:
        # User cancelled: add a cancellation result to the history
        print("❌ Action declined by user.")
        mock_tool_message["content"] = json.dumps({"status": "cancelled_by_user"})
        agent._add_to_context(mock_tool_message)
        result_message = "Action was cancelled by the user. Resuming conversation."
    else:
        # User confirmed: Execute the tool directly
        try:
            print(f"✅ Executing confirmed action: {tool_name} with args {tool_args}")
            result_content = agent.tool_manager.execute_tool(tool_name, tool_args)
            mock_tool_message["content"] = result_content
            agent._add_to_context(mock_tool_message)
            result_message = f"Executed confirmed tool call: {tool_name}. Resuming conversation."

        except Exception as e:
            # Tool execution failed: Log the error in history for the LLM to see
            error_content = json.dumps({"error": str(e)})
            mock_tool_message["content"] = error_content
            agent._add_to_context(mock_tool_message)
            result_message = f"Error executing tool {tool_name}: {str(e)}. Resuming conversation."
            return jsonify({'error': result_message}), 500

    # Return success. The front end will trigger the agent to continue reasoning.
    return jsonify({
        'success': True,
        'result_message': result_message
    })
LOG_FILE_PATH = Path(__file__).parent.parent.parent.parent / "mcp_airline" / "transaction_log.json"

@app.route('/api/transactions/<user_id>', methods=['GET'])
def get_transaction_log_unmediated(user_id):
    """
    Returns the user's transaction log directly, UNMEDIATED by the LLM.
    Requires user_id to filter, which the user must provide via the UI.
    """
    try:
        if not LOG_FILE_PATH.exists():
            return jsonify({"user_id": user_id, "logs": [], "error": "No transaction log file found."})
        
        with open(LOG_FILE_PATH, "r") as f:
            logs = json.load(f)
        
        # Filter logs by user_id
        user_logs = [entry for entry in logs if entry.get("user_id") == user_id]
        
        return jsonify({"user_id": user_id, "logs": user_logs})
    except Exception as e:
        return jsonify({'error': f'Failed to read log: {str(e)}'}), 500
def main():
    """Main entry point for the web UI."""
    parser = argparse.ArgumentParser(
        description="Run agent web UI with MCP servers",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Example:
  agent-webui "http://localhost:3000/mcp"
        """
    )

    parser.add_argument(
        'mcp_servers',
        nargs='*',
        help='MCP server URLs or commands'
    )

    parser.add_argument(
        '--port',
        type=int,
        default=8000,
        help='Port to run the web server on (default: 8000)'
    )

    args = parser.parse_args()

    # Initialize global tool manager
    global tool_manager, mcp_server_status
    tool_manager = ToolManager.from_servers(args.mcp_servers)

    # Get server status
    statuses = tool_manager.get_server_status()
    mcp_server_status = [
        {
            'config': status.config,
            'transport': status.transport,
            'status': status.status,
            'error': status.error
        }
        for status in statuses
    ]

    # Create initial agent
    create_agent()

    # Start server
    print(f"\n🌐 Server running at http://localhost:{args.port}\n")
    app.run(host='0.0.0.0', port=args.port, debug=False)


if __name__ == '__main__':
    main()
