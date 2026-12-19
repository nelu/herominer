from jinja2 import Template

from ..driver.config import JSONConfig
from ..driver.runtime import player as driver
from .city.navigation import back_to_lobby
from ..utils.log import logger
from . import social
from .actions import play_action
from .lifecycle import open_game
from ..utils import session

log = logger(__name__)


def config():
    return JSONConfig('chat.json')


# TODO: Implement chat
def send_chat_msg(message):
    # session.persist("chat-sendmsg.txt", message)
    # Execute chatbot message action
    r = open_game() and driver.to_clipboard(message).start("chat/chatbot-send-message")
    driver.to_clipboard("")

    back_to_lobby()
    return r


def announce_bonus_links():
    # Check for new bonus links
    links = social.get_valid_bonus_links()

    if links:
        links = isinstance(links, list) and links or [links]
        log.info(f"announce_bonus_links: new links - {links}")
        templates = social.config().get('templates', {})
        template = templates.get('announce_chat_msg')
        if not template:
            log.warning("announce_bonus_links: missing social.json announce_chat_msg template")
            return
        message = Template(template).render(links=links)

        send_chat_msg(message)

        # Cleanup
        social.delete_valid_bonus_links()


def send_chat_image():
    """Handles automated chat interactions, sending images and bonus links if applicable."""
    log.info("send_chat_image: Sending chat image.")
    r = play_action("chat/send-chat-img")
    return r
