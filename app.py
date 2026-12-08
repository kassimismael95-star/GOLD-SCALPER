from web_bot_bridge import create_blueprint

def get_bridge_identity():
    # Replace this with your WEB server's real authenticated-user lookup.
    # Never trust user_id or role supplied in browser JSON.
    user = get_current_authenticated_user()

    if not user:
        return None

    return {
        "user_id": str(user.id),
        "role": user.role,
        "is_active": bool(user.is_active),
    }

app.register_blueprint(
    create_blueprint(get_bridge_identity)
)
