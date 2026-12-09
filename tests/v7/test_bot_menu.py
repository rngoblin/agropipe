import json
from pathlib import Path
import tempfile
from unittest import TestCase
import httpx
from agroscan_v7 import bot_menu,conversation
from agroscan_v7.max_http import MAXHTTPTransport
from agroscan_v7.store import Conflict


class BotMenuTests(TestCase):
    def test_native_commands_have_existing_scoped_dialogue_handlers(self):
        expected={'start':'welcome','new':'start_new','cases':'cases','status':'status','help':'help','limits':'terms'}
        for name,action in expected.items(): self.assertEqual(conversation.control('/'+name),action)
        for name,action in [('Новый кейс','start_new'),('Мои кейсы','cases'),('Старт','welcome')]:
            self.assertEqual(conversation.control(name),action)

    def test_navigation_preserves_finish_button_and_sends_only_message_buttons(self):
        requests=[]
        def wire(request):
            requests.append(request);return httpx.Response(200,json={'message':{'body':{'mid':'mid.test'}}})
        client=httpx.Client(transport=httpx.MockTransport(wire))
        transport=MAXHTTPTransport('synthetic-token',client=client,media_hosts={'st.max.ru'},recipient='10001')
        transport.send_notice('10001','Материалы сохранены',finish_button=True,navigation=True)
        keyboard=json.loads(requests[0].content)['attachments'][0]
        buttons=[b for row in keyboard['payload']['buttons'] for b in row]
        self.assertIn('Получить заключение',[b['text'] for b in buttons])
        self.assertIn('Новый кейс',[b['text'] for b in buttons])
        self.assertTrue(all(b['type']=='message' for b in buttons))
        self.assertEqual(str(requests[0].url),'https://platform-api2.max.ru/messages?user_id=10001')
        client.close()

    def configure(self,*,bot='90001',timeout=False,apply=True,custom=None):
        requests=[];state=list(custom or [{'name':'custom','description':'Существующая команда'}])
        def wire(request):
            requests.append(request)
            if request.method=='GET':return httpx.Response(200,json={'user_id':int(bot),'commands':state})
            self.assertEqual(request.method,'PATCH');self.assertEqual(request.url.path,'/me/commands')
            if apply:state[:]=json.loads(request.content)['commands']
            if timeout:raise httpx.ReadTimeout('synthetic lost ACK')
            return httpx.Response(200,json={'commands':state})
        with tempfile.TemporaryDirectory() as tmp,httpx.Client(transport=httpx.MockTransport(wire)) as client:
            backup=Path(tmp)/'menu.json'
            result=bot_menu.configure(client,'synthetic-token','90001',backup=backup)
            saved=json.loads(backup.read_text()) if backup.exists() else None
        return result,requests,saved

    def test_commands_update_is_identity_bound_preserves_custom_commands_and_backup(self):
        result,requests,saved=self.configure()
        self.assertEqual(result['commands'][-1],'custom')
        self.assertEqual(saved,{'bot':'90001','commands':[{'name':'custom','description':'Существующая команда'}]})
        self.assertEqual([r.method for r in requests],['GET','PATCH','GET'])
        self.assertTrue(all('/messages' not in r.url.path for r in requests))

    def test_wrong_bot_and_command_overflow_are_rejected_before_profile_write(self):
        with self.assertRaisesRegex(Conflict,'bot_mismatch'):self.configure(bot='90002')
        with self.assertRaisesRegex(Conflict,'commands_invalid'):
            self.configure(custom=[{'name':'custom'+str(i)} for i in range(32)])

    def test_lost_profile_ack_is_resolved_by_readback_without_repeating_the_patch(self):
        result,requests,_=self.configure(timeout=True)
        self.assertEqual(result['status'],'configured')
        self.assertEqual(sum(r.method=='PATCH' for r in requests),1)
        with self.assertRaisesRegex(Conflict,'unconfirmed'):self.configure(timeout=True,apply=False)
