jQuery(function($) {

    document.issParams = {
        currentSortDirection: '',
        currentSortField: '',
        currentActiveForm: ''
    };

    function hasFormValidation() {

        return (typeof document.createElement( 'input' ).checkValidity == 'function');

    }

    function setSelectedRegionTitle() {
        var block = $('#is-regions');
        var a = block.find('.active');

        if(a.length == 0)
            return;

        $newTitle = a.text();
        $('a.region').text($newTitle);

        return false;
    }

    function count_property(obj)
    {
        var count = 0;
        for(var property in obj)
        {
            if(obj.hasOwnProperty(property)) count++;
        }
        return count;
    }

    $('.search_bar .extended').click(function() {
        $('.extended_search').slideToggle('slow');
        return false;
    });

    $('.extended_search .selection .all').click(function() {
        $('.extended_search .column input').attr('checked', 'checked')
        return false;
    });

    $('.extended_search .selection .none').click(function() {
        $('.extended_search .column input').removeAttr('checked')
        return false;
    });

    $('.extended_search .selection .invert').click(function() {
        $('.extended_search .column input').each(function() {
            if ($(this).attr('checked')) {
                $(this).removeAttr('checked');
            }
            else {
                $(this).attr('checked', 'checked')
            }
        });
        return false;
    });

    $('.search_bar a.region').click(function() {
        $('#is-regions').toggle();
        return false;
    });

    $('#is-regions a').click(function() {
        var block = $('#is-regions');
        var aList = block.find('a');
        var input = block.find('input');
        var a = $(this);

        input.attr('value', a.attr('rel'));
        aList.removeClass('active');
        a.addClass('active');
        block.hide();

        setSelectedRegionTitle();

        return false;
    });

    $('#is-regions').click(function(e) {
        e.stopPropagation();
    });

    $(document).click(function(e) {
        $('#is-regions:visible').hide();
    });

    $('[type=checkbox]').focus(function () {
        $(this).blur();
    });

    $.fn.html5ValidateForm = function (){

        var _this = $(this);
        var _result = true;
        var messages = {
            numeric:'Поле должно содержать только цифры',
            date:'Поле должно содержать дату в формате дд.мм.гг',
            required:'Это поле обязательно должно быть заполнено'
        }

        if (!_this.is('form'))
        {
            return false;
        }

        _this.find('input,select,textarea').each(function(){

            if(hasFormValidation() && !this.checkValidity())
            {
                var _this = $(this);

                _this.addClass('invalid');

                if(_this.attr('data-type'))
                {
                    _this.attr('title',messages[_this.attr('data-type')]);
                }
                if(_this.attr('required'))
                {
                    _this.attr('title',messages['required'])
                }

                _result = false;

            }

        })

        return _result;

    }

    function beforeSubmit() {
        $('.iss').css("position","relative");
        $('.iss-tender').css('display','block');
        $('.iss-tender-doc').css('display','none');
        //$('.iss').html('<div style="z-index: 50;opactity: 1; left: 50%; margin-left: -70px; top: 40%;  position: absolute; background: #fff;border: 1px solid #000; padding: 10px;"><img align=left src="/bdip/img/media_fssp_decor_is_4-0.gif" />&nbsp;загрузка данных</div>'+$('.iss').html());
        //$('form').find('input[type=submit]').toggle().after('<div class="c-btn b-form__btn c-btn--gray c-btn--size2 f-loading">Поиск</div>');
        $('.iss').css("opacity","0.7");
        $('.search_bar').css("margin-top","50px");
        document.documentElement.scrollTop  = 0;
        document.body.scrollTop  = 0;
        return true;
    }

    function afterSubmit()  {
        $('.iss').css("opacity","1");
        $('.search_bar').css("margin-top","0");
        $('.is-form').find('input[type=submit]').toggle().next('.f-loading').remove();
        //$('form').find('input[type=submit]').each(function(){
        //    $(this).toggle().next('.f-loading').remove();
        //});
        //$('.search_bar').find('input[type=submit]').each(function(){
        //    $(this).toggle().next('.f-loading').remove();
        //});
    }


    $('.pagination-is a').on('click',function(event) {
        var href = $(this).attr('href');
        beforeSubmit();
        $.ajax({
            type: "GET",
            dataType: 'html',
            success: (function (response){
                $('.iss').html(response);
                afterSubmit();
                document.documentElement.scrollTop  = 0;
                document.body.scrollTop  = 0;
            }),
            url: href
        });
        return false;
    });

    $('.pag-tender').on('click',function(event) {
        beforeSubmit();
        $.ajax({
            type: "GET",
            dataType: 'html',
            success: (function (response){
                $('.iss').html(response);
                afterSubmit();
                document.documentElement.scrollTop  = 0;
                document.body.scrollTop  = 0;
            }),
            url: '/is/ajax-iss-tender.php',
            data: $(this).attr('href')
        });
        return false;
    });

    $(document).ready(function() {
        var tmp = new Array();		// два вспомагательных
        var tmp2 = new Array();		// массива

        var get = location.search;	// строка GET запроса
        if(get != '')
        {
            tmp = (get.substr(1)).split('&');	// разделяем переменные
            if(tmp.length==4){
                tmp2 = tmp[3].split('=');
                if (tmp[1] == 'is[variant]=3' && tmp[2] == 's=ip' && tmp2[0]== 'ip_number' && /\d+\/\d{2}\/(\d{2}\/\d{2}|\d{5}-ИП)/.test(tmp2[1]))
                {
                    beforeSubmit();
                    $.ajax({
                        type: "GET",
                        dataType: 'html',
                        success: (function (response){
                            $('.iss').html(response);
                            afterSubmit();
                            document.documentElement.scrollTop  = 0;
                            document.body.scrollTop  = 0;
                        }),
                        target: '.iss',
                        data: location.search,
                        url: '/is/ajax-iss.php'+location.search
                    });
                    return false;
                }
            }}
    });

    $('#is-regular').submit(function() {
        var action = $(this).attr('action');
        $('#is-regular').ajaxSubmit({
            beforeSubmit:  beforeSubmit,
            success: (function (){
                afterSubmit();
            }),
            data:{is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection}},
            target: '.iss',
            url: action
        });

        document.issParams.currentActiveForm = this.id;

        return false;
    });

    $('#is-extended').submit(function(){

        if(!$(this).html5ValidateForm())
        {
            return false;
        }
        var action = $(this).attr('action');
        $('#is-extended').ajaxSubmit({
            beforeSubmit:  beforeSubmit,
            success: (function (){
                afterSubmit();
            }),
            data:{is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection}},
            target: '.iss',
            url: action
        });

        document.issParams.currentActiveForm = this.id;

        return false;
    });


    $('.ip-form').submit(function() {

        if(!$(this).html5ValidateForm())
        {
            return false;
        }
        var action = $(this).attr('action');
        $(this).ajaxSubmit({
            beforeSubmit:  beforeSubmit,
            success: (function (){
                afterSubmit();
            }),
            data:{is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection}},
            target: '.iss',
            url: action+location.search
        });

        document.issParams.currentActiveForm = this.id;

        return false;
    });


    $('#sub_fiz').click(function() {
        $(this).parent().submit();
        return false;
    });

    $('#sub_yur').click(function() {
        $(this).parent().submit();
        return false;
    });

    $('#sub_num').click(function() {
        $(this).parent().submit();
        return false;
    });

    $('#sub_all').click(function() {
        $(this).parent().submit();
        return false;
    });

    $('#sub_regular').click(function() {
        $(this).parent().submit();
        return false;
    });


    setSelectedRegionTitle();

    $('#region-all-handler').click(function(){

        $('#is-regular .region-all, #is-extended .region-all').attr('value', 1);

        if($('#is-extended:visible').length > 0)
        {
            var form = $('#is-extended');
        }
        else
        {
            var form = $('#is-regular');
        }
        var data = {is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection, all:1}};
        $.each($(form).serializeArray(), function(_, kv) {
            if (kv.name == 'is[region_id][]' || kv.name == 'system')
            {
                if (data.hasOwnProperty(kv.name)) {
                    data[kv.name] = $.makeArray(data[kv.name]);
                    data[kv.name].push(kv.value);
                }
                else {
                    data[kv.name] = kv.value;
                }
            }

        });
        var action = $('#is-regular').attr('action');
        $.ajax({
            beforeSubmit:  beforeSubmit,
            type: "GET",
            data: data,
            dataType: 'html',
            success: (function (response){
                $('.iss').html(response);
                afterSubmit();
                document.documentElement.scrollTop  = 0;
                document.body.scrollTop  = 0;
            }),
            url: action
        });

        $('#is-regular .region-all, #is-extended .region-all').attr('value', 0);

        document.issParams.currentActiveForm = form.attr('id');

        return false;
    });

    /*------------------ start tender ---------------------------*/

    $('#is-regular-tender .input-submit').click(function() {
        $('#is-regular-tender').submit();
        return false;
    });

    $('#region-all-handler-tender').click(function(){

        $('#is-regular-tender .region-all, #is-extended-tender .region-all').attr('value', 1);

        if($('#is-extended:visible').length > 0) {
            $('#is-extended-tender').submit();
        } else {
            $('#is-regular-tender').submit();
        }

        $('#is-regular-tender .region-all, #is-extended-tender .region-all').attr('value', 0);

        return false;
    });

    $('#is-regular-tender').submit(function() {

        $('#is-regular-tender').ajaxSubmit({
            beforeSubmit:  beforeSubmit,
            success: (function (){
                afterSubmit();
            }),
            data:{is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection}},
            target: '.iss',
            url: '/is/ajax-iss-tender.php'
        });

        document.issParams.currentActiveForm = this.id;

        return false;
    });

    $('#is-extended-tender').submit(function(){

        if(!$(this).html5ValidateForm())
        {
            return false;
        }

        $('#is-extended-tender').ajaxSubmit({
            beforeSubmit:  beforeSubmit,
            success: (function (){
                afterSubmit();
            }),
            data:{is:{sort_field:document.issParams.currentSortField, sort_direction:document.issParams.currentSortDirection}},
            target: '.iss',
            url: '/is/ajax-iss-tender.php'
        });

        document.issParams.currentActiveForm = this.id;

        return false;
    });

    $('html').delegate('.showTenderDoc','click',function(event){
        event.preventDefault();
        beforeShowDoc();
        $.ajax({
            type: "GET",
            dataType: 'html',
            success: (function (response){
                $('.iss-tender-doc').html(response);
                afterShowDoc();
                document.documentElement.scrollTop  = 0;
                document.body.scrollTop  = 0;
                $('.iss-tender').css('display','none');
                $('.iss-tender-doc').css('display','block');
            }),
            url: '/tender/',
            data: $(this).attr('href')
        });
        return false;
    });

    $('.tender-back').on('click',function(event) {
        event.preventDefault();
        $('.iss-tender').css('display','block');
        $('.iss-tender-doc').find('.iss').remove();
        return false;
    });

    function beforeShowDoc() {
        $('.iss').css("position","relative");
        $('.iss-tender').css('display','block');
        $('.iss-tender-doc').css('display','none');
        //$('.iss').html('<div id="tender-loader" style="z-index: 50;opactity: 1; left: 50%; margin-left: -70px; top: 40%;  position: absolute; background: #fff;border: 1px solid #000; padding: 10px;"><img align=left src="/bdip/img/media_fssp_decor_is_4-0.gif" />&nbsp;загрузка данных</div>'+$('.iss').html());
        //$('form').find('input[type=submit]').toggle().after('<div class="c-btn b-form__btn c-btn--gray c-btn--size2 f-loading">Поиск</div>');
        $('.iss').css("opacity","0.7");
        $('.search_bar').css("margin-top","50px");
        document.documentElement.scrollTop  = 0;
        document.body.scrollTop  = 0;
        return true;
    }

    function afterShowDoc()  {
        $('.iss').css("opacity","1");
        $('.search_bar').css("margin-top","0");
        $('#tender-loader').remove();
        $('.is-form').find('input[type=submit]').toggle().next('.f-loading').remove();
        //$('.search_bar').find('input[type=submit]').each(function(){
        //    $(this).toggle().next('.f-loading').remove();
        //});
        //$('form').find('input[type=submit]').each(function(){
        //    $(this).toggle().next('.f-loading').remove();
        //});
    }


    /*-------------------- end tender ----------------------------------*/


    $('#capcha-submit').on('click',function(event){

        if(event.preventDefault)
        {
            event.preventDefault();
        }
        else
        {
            event.returnValue = false;
        }
        $('#capcha').prepend('<input type="hidden" name="t" value="eb6237r6793v6f" />');
        $('#capcha').submit();
        return false;
    });

    $('#capcha').on('submit',function(event){
        if(event.preventDefault)
        {
            event.preventDefault();
        }
        else
        {
            event.returnValue = false;
        }
        var url = $(this).attr('url');

        $('#capcha').ajaxSubmit({
            type: "POST",
            dataType: 'html',
            beforeSubmit:  (function (){
                //$('.cap').html('<div style="opactity: 1; left: 50%; margin-left: -70px; top: 40%; position: relative; width:150px; margin-bottom:20px; background: #fff;border: 1px solid #000; padding: 10px;"><img align=left src="/bdip/img/media_fssp_decor_is_4-0.gif" />&nbsp;загрузка данных</div>');
                //$('form').find('input[type=submit]').toggle().after('<div class="c-btn b-form__btn c-btn--gray c-btn--size2 f-loading">Поиск</div>');
                $('.cap').css("opacity","0.7");
                $("#capcha").remove();
            }),
            success: (function (response){
                $('.iss').html(response);
                $(".cap").html('');
                $('.cap').css("opacity","1");
                $('.search_bar').css("margin-top","0");
            }),
            url: url
        });
        return false;
    });

    ///------------------------------------------------------


    //printable page here
    $('html').delegate('#print-page','click',function(event){
        event.preventDefault();
        if(window.onPrintVersion == undefined)
            window.onPrintVersion = false;

        if(window.printPageHtml == undefined)
        {
            jQuery.ajaxSetup({
                async:false
            });

            $.get('/is/print_base.php',function(data){
                window.printPageHtml = data;

            });
        }

        var _html = $('html');

        if (window.onPrintVersion == false)
        {
            var _content = $('div.iss').html();
            var _curentDate = $('div.time').html();
            var _crumbs = $('div.crumbs').html();

            _html.find('#app').css('display','none');
            $('#gosmonitor_widget_wrapper_main, #mkgu-widget, #it-widget-btn').css('display','none');

            _html.find('body').append('<div id="print">'+window.printPageHtml+'</div>');

            var _printDiv = $('#print');
            _printDiv.css({
                'width'	: '1060px',
                'margin'	: '0 auto',
                'padding'	: 0
            });

            _printDiv.find('#print-content').html('<div style="font-size: 0.752307em;">'+_content+'</div>');

            _printDiv.find('.print').remove();

            _printDiv.find('.time').html(_curentDate);

            _printDiv.find('.crumbs').html(_crumbs);
            $('.tender-back').css('display','none');
            window.onPrintVersion = true;
        }
        else
        {
            _html.find('#print').remove();
            _html.find('#app').css('display','flex');
            $('#gosmonitor_widget_wrapper_main, #mkgu-widget, #it-widget-btn').css('display','block');
            $('.tender-back').css('display','block');
            window.onPrintVersion = false;
        }

    });

    $("input[name='is[inn]']").keyup(function(){
        var _this = $(this);
        if (_this.val() == '')
        {
            $("input[name='is[drtr_name]']").attr('required',"1");
        }
        else
        {
            $("input[name='is[drtr_name]']").removeAttr('required').removeClass();
        }
    });

    $("input[name='is[drtr_name]']").keyup(function(){
        var _this = $(this);
        if (_this.val() == '')
        {
            $("input[name='is[inn]']").attr('required',"1");
        }
        else
        {
            $("input[name='is[inn]']").removeAttr('required').removeClass();
        }
    });



/// -----------------------------------------------
/// ----------------validation---------------------
    $('.search_bar').delegate('input, select, textarea','blur',function(e){

        var _this = $(this);

        var messages = {
            numeric:'Поле должно содержать только цифры',
            date:'Поле должно содержать дату в формате дд.мм.гггг',
            required:'Это поле обязательно должно быть заполнено'
        }

        if(hasFormValidation() && !this.checkValidity())
        {
            _this.addClass('invalid');

            if(_this.attr('data-type'))
            {
                _this.attr('title',messages[_this.attr('data-type')]);
            }
            if(_this.attr('required'))
            {
                _this.attr('title',messages['required'])
            }

        }
        else
        {
            $(this).removeClass('invalid');
            _this.attr('title','');
        }
    })


///------------------------------------------------------
///---------------------сортировка-----------------------
    $('#content').delegate('.iss-sort','click', function(){

        var _this = $(this);

        if (_this.attr('data-sort-field') == document.issParams.currentSortField)
        {
            if(!document.issParams.currentSortDirection || document.issParams.currentSortDirection == '')
            {
                document.issParams.currentSortDirection = 'ASC';
            }
            else if (document.issParams.currentSortDirection == 'ASC')
            {
                document.issParams.currentSortDirection = 'DESC';
            }
            else
            {
                document.issParams.currentSortDirection = '';
            }
        }
        else
        {
            document.issParams.currentSortField = _this.attr('data-sort-field');
            document.issParams.currentSortDirection = 'ASC';
        }
        $('#'+document.issParams.currentActiveForm).submit();

    })

    function checkDisplayability(key,data) {
        return ((key in data) && (data[key].length != 0));
    }

    function getParts(data,service) {
        var parts = {};
        var fields = ['title','comment','icons','icons2','top-icons','banner','subtitle','others'];
        for (var field in fields)
        {
            parts[fields[field]] = '';
        }

        if (((data['debt-rest'] > '250000') && (service == 'qiwi')) ||
            ((data['debt-rest'] > '14625') && (service == 'yandexmoney')))
        {
            parts['class'] = 'debt-popup_show ';
            parts['href'] = 'data-href="' + data['url'] + data['data-ip'] + '" href="#"';
        }
        else if (service == 'systemagorod' && !data['url']){
            parts['class'] = '';
            parts['href'] = '';
        }
        else
        {
            parts['class'] = (service == 'robokassa') ? 'pay-icons-fr ' : '';
            parts['href'] = 'href="' + data['url'] + data['data-ip'] + '"';
        }

        if (checkDisplayability('title',data) && !data['hide_title'])
        {
            parts['title'] = '<b>' + data['title'] + '</b>';
        }
        if (checkDisplayability('comment',data) && !data['hide_comment'])
        {
            parts['comment'] += '<sup>' + data['comment'] + '</sup>';
        }
        if (checkDisplayability('icons',data))
        {
            for (var j in data['icons'])
            {
                var _class = (service == 'receipt') ? 'class="no-border"' : '';
                parts['icons'] += '<td><img ' + _class + ' src="/bdip/img/' + data['icons'][j] + '" alt="" /></td>';
            }
            parts['icons'] = '<div class="pay-ico-list"><table><tr>' + parts['icons'] + '</tr></table></div>';
        }
        if (checkDisplayability('icons2',data))
        {
            for (var j in data['icons2'])
            {
                parts['icons2'] += '<td><img src="/bdip/img/' + data['icons2'][j] + '" alt="" /></td>';
            }
            parts['icons2'] = '<div class="pay-ico-list" style="padding: 0 0 0 20px; margin: 0;"><table><tr>' + parts['icons2'] + '</tr></table></div>';
        }
        if (checkDisplayability('top-icons',data))
        {
            for (var j in data['top-icons'])
            {
                parts['top-icons'] += '<td><img ' + _class + ' src="/bdip/img/' + data['top-icons'][j] + '" alt="" /></td>';
            }
            parts['top-icons'] = '<div class="pay-ico-list"><table><tr>' + parts['top-icons'] + '</tr></table></div>';
        }
        if (checkDisplayability('banner',data))
        {
            parts['banner'] = '<img src="/bdip/img/' + data['banner'] + '" alt="" />';
        }
        if (checkDisplayability('subtitle',data))
        {
            parts['subtitle'] = data['subtitle'];
        }
        if (data['others'])
        {
            parts['others'] = '<span class="pay-more">и другие</span>';
        }

        return parts;
    }

    $('#content').delegate('.btn-pay', 'click', function(){

        var _this = $(this);

        if(_this.hasClass('active'))
        {
            _this.parent().find('.pay-drop-down').remove();
            _this.toggleClass('active');
            return;
        }

        $('.pay-drop-down').remove();
        $('.btn-pay').removeClass('active');

        var html = '<ul class="pay-drop-down"><div class="pay-left-column">';
        var _services = window['_ipServices'];
        var services = {
            "epgu":{},
            "receipt":{}
        };
        for (var service in services) {
            if (service in _services) services[service] = _services[service];
        }
        var i = 0;
        var amount_services = count_property(services);
        var pay_drop_down_width = null;
        for (var service in services) {
            services[service]['debt-rest'] = parseInt(_this.attr('debt-rest'));
            services[service]['data-ip'] = _this.attr('data-ip');
            services[service]['data-uin'] = _this.attr('data-uin');
            var parts = getParts(services[service],service);
            var add = '';
            var style = '';
            i++;

            parts['class'] += service + ' pay-cell-' + i;

            add += '<div class="pay-info">' + parts['banner'] + parts['top-icons'] + parts['title'] + parts['subtitle'] + parts['comment'] + '</div>';
            add += parts['icons'] + parts['icons2'] + parts['others'];

            if(service == 'systemagorod' && !parts['href']){
                html += '<li class="' + parts['class'] + '"></li>';
            } else {
                html += '<li ' + style + ' class="' + parts['class'] + '">'+ '<a class="pay-link" target="_blank" data-type="' + service + '" ' + parts['href'] + '>' + add + '</a></li>';
            }

            if(service == 'epgu'){
                html += '</div><div class="pay-right-column">';
            }
        }
        html += '</div></ul>';

        $(this).toggleClass('active').parent().append(html);
        $(".pay-drop-down").prepend('<span class="corner1"></span><span class="corner2"></span>');

        var offset_w = $(window).scrollTop() + $(window).height();
        var offset_p =  $(".pay-drop-down").offset().top + $(".pay-drop-down").height();
        var top =  $(".pay-drop-down").css('top');
        if (offset_p > offset_w - 50)
        {
            $('html, body').animate({scrollTop: $(window).scrollTop() + (offset_p - offset_w) + 50},800)
        }

        if(pay_drop_down_width) $(".pay-drop-down").css("width",pay_drop_down_width);
        $(".pay-drop-down").css({top:parseInt(top)+30,opacity:0}).animate({top: top, opacity: 1}, 300);

    });

    $('#content').delegate('.pay-drop-down', 'mouseleave', function(){
        $(this).parent().find('.btn-pay').toggleClass('active');
        $(this).remove();
    });

    $('#content').delegate('.debt-popup_show', 'click', function(e){
        e.preventDefault();
        var self = $(this);
        var popup = $('.debt-popup');
        var service = self.find('.pay-link').data('type');
        var href = self.find('.pay-link').data('href');

        if ( service == 'qiwi')
            $('.debt-popup .dynamic_num').html('250 000');
        else if ( service == 'yandexmoney')
            $('.debt-popup .dynamic_num').html('14 625');

        popup.fadeIn(200, function(){
            var link = popup.find('.debt');
            link.attr('href',  href);
        });
        return false;
    });

    $('#content').delegate('.dp-close', 'click', function(e) {
        e.preventDefault();
        $(this).parent().fadeOut(200);
    });

    $('#content').delegate('.debt', 'click', function(){
        $(this).closest('.debt-popup').hide();
    });

});


