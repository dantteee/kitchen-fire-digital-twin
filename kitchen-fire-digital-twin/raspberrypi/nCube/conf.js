/**
 * Created by Il Yeup, Ahn in KETI on 2017-02-23.
 * Kitchen unattended-cooking fire prevention digital twin - Raspberry Pi nCube settings
 * (only the [EDIT] parts were changed from the original nCube-Thyme 2.3.3 conf.js)
 *
 * Usage: replace conf.js in the nCube-Thyme folder with this file, then  node thyme.js
 *
 * Containers
 *   status : Raspberry Pi (kitchen_watch.py) -> Mobius   person / cookware detection state
 *   command: resource browser (admin)        -> Mobius   stove_on, gas_off, reset ... (read by server PC and Pi)
 *   alert  : server PC (kitchen_server.py)   -> Mobius   away warning level (Pi subscribes and shows it)
 *   log    : server PC                       -> Mobius   away records (start, end, max level, resolution)
 */

/**
 * Copyright (c) 2018, OCEAN
 * All rights reserved.
 * Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:
 * 1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
 * 2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
 * 3. The name of the author may not be used to endorse or promote products derived from this software without specific prior written permission.
 * THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
 */

var ip = require("ip");

var conf = {};
var cse = {};
var ae = {};
var cnt_arr = [];
var sub_arr = [];
var acp = {};

conf.useprotocol = 'http'; // select one for 'http' or 'mqtt' or 'coap' or 'ws'

conf.sim = 'disable'; // enable / disable

// build cse
// [EDIT] IP of the server computer (Mobius). If the Wi-Fi changes, check with ipconfig and update.
cse.host        = '10.184.110.77';
cse.port        = '7579';
cse.name        = 'Mobius';
cse.id          = '/Mobius2';
cse.mqttport    = '1883';
cse.wsport      = '7577';

// build ae
// [EDIT] AE name. Must match AE_NAME in mobius_client.py on the server computer.
ae.name         = 'KitchenGuard';

ae.id           = 'S'+ae.name;

ae.parent       = '/' + cse.name;
ae.appid        = 'kitchen_guard';         // [EDIT]
ae.port         = '9727';
ae.bodytype     = 'json'; // select 'json' or 'xml' or 'cbor'
ae.tasport      = '3105';                  // kitchen_watch.py connects to this port

// build cnt  [EDIT] four containers
var count = 0;
['status', 'command', 'alert', 'log'].forEach(function (name) {
    cnt_arr[count] = {};
    cnt_arr[count].parent = '/' + cse.name + '/' + ae.name;
    cnt_arr[count++].name = name;
});

// build sub  [EDIT] forward new admin commands (command) and server alerts (alert) to kitchen_watch.py
count = 0;
sub_arr[count] = {};
sub_arr[count].parent = '/' + cse.name + '/' + ae.name + '/command';
sub_arr[count].name = 'sub-command';
sub_arr[count++].nu = 'mqtt://' + cse.host + '/' + ae.id;
sub_arr[count] = {};
sub_arr[count].parent = '/' + cse.name + '/' + ae.name + '/alert';
sub_arr[count].name = 'sub-alert';
sub_arr[count++].nu = 'mqtt://' + cse.host + '/' + ae.id;

// build acp: not complete
acp.parent = '/' + cse.name + '/' + ae.name;
acp.name = 'acp-' + ae.name;
acp.id = ae.id;


conf.usesecure  = 'disable';

if(conf.usesecure === 'enable') {
    cse.mqttport = '8883';
}

conf.cse = cse;
conf.ae = ae;
conf.cnt = cnt_arr;
conf.sub = sub_arr;
conf.acp = acp;


module.exports = conf;
