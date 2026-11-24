/**
 * Created by arhangeldse on 25.05.15.
 */

jQuery(function ($) {

    var loader = $('<div class="c-btn b-form__btn c-btn--gray c-btn--size2 f-loading">Загрузка данных</div>');

    loader.css({
        'margin': '150px auto 0',
        'position': 'absolute',
        'left': 0,
        'right': 0,
        'width': 300,
        'z-index': 10,
        'text-align': 'center'
    });

    // paginator
    //$('.npagination-is').on('click', 'a',function(event) {
    $(document).on('click', '.npagination-is a', function (event) {
        $('.iss').first().css("opacity", "0.5").before(loader);
        $('.search_bar').css("margin-top", "50px");
        var offset = $('.iss').offset();
        var top = offset.top;
        $('html, body').animate({scrollTop: top}, 500);
        var url = $(this).attr('href');
        $.getJSON(url + "&callback=?")
            .done(function (response) {
                var data = response.data;
                var e = response.e ?  response.e : undefined;
                if (!findCaptcha(data, e)) {
                    $('.iss').css("opacity", "1").html(data);
                    loader.detach();
                    $('.is-form').find('input[type=submit]').show().next('.f-loading').remove();
                }
            });

        $('.f-loading').remove();
        $('.iss').css("opacity", "1");
        return false;
    });

    function empty(attr) {
        if (attr === '' || attr === undefined || attr === false) return true;
        return false;
    }

    function nbeforeSubmit(formData, jqForm, options) {
        $('.iss').css("position", "relative");
        // $('.iss').css("opacity","0.7");

        var offset = $('.iss').offset();
        var top = offset.top;

        $('html, body').animate({scrollTop: top}, 500);

        if (document.issParams.currentSortDirection) {
            formData.push(
                {
                    name: 'is[sort_direction]',
                    value: document.issParams.currentSortDirection,
                    type: 'hidden'
                }
            );
            $('.is-form').find('#sub_regular').toggle().next('.f-loading').remove();
            //$('html, body').animate({scrollTop:top}, 500);

        }
        if (document.issParams.currentSortField) {
            formData.push(
                {
                    name: 'is[sort_field]',
                    value: document.issParams.currentSortField,
                    type: 'hidden'
                }
            );
            $('.is-form').find('#sub_regular').toggle().next('.f-loading').remove();
        }

        var action = (empty(jqForm.attr('action'))) ? search_host : jqForm.attr('action');
        var url = (empty(jqForm.attr('url'))) ? '?' : jqForm.attr('url') + '&';
        var param = $.param(formData);
        var data = '';

        $.ajax({
            timeout: 120000,
            ifModified: true,
            url: action + url + "callback=?",
            method: 'GET',
            dataType: 'json',
            data: param,
            success: function(response) {
                data = response.data;
                var e = response.e ?  response.e : undefined;
                updateIss(data, e);
            },
            error: function() {
                data = '<div class="results"><div class="b-search-message t-warning m_b2 hgt2-re">' +
                    '<button class="b-search-message__close e-closeparent"></button>' +
                    '<div class="b-search-message__text"><h4>Ваш запрос обрабатывается</h4>' +
                    '<p>Попробуйте позже</p></div>' +
                    '</div></div>';
                updateIss(data);
            }
        });

        function updateIss(data, e){
            if (!findCaptcha(data, e)) {
                $('.popup-but-close').trigger('click');
                data = changeMsg(data);
                $('.iss').css("opacity", "1").html(data);
                loader.detach();
                $('.is-form').find('input[type=submit]').show().next('.f-loading').remove();
                $('#sub_regular').show();
                $('.show_res').not('#nregion-all-handler').show();
            }
        }

        return false;
    }

    function changeMsg(data) {
        if (data && ~data.indexOf('По вашему запросу ничего не найдено')) {
            data = '<div class="results"><div class="b-search-message m_b2 hgt2">' +
                '<button class="b-search-message__close e-closeparent"></button>' +
                '<div class="b-search-message__text"><h4>По вашему запросу ничего не найдено</h4></div>' +
                '</div></div>';
        }

        return data;
    }

    function findCaptcha(data, e) {
        if (data.indexOf('captcha-popup') + 1) {

            if (~data.indexOf('Неверно введен код')) {
                fn_openmodal(data, 'capcha', false, true);
                $('.empty').hide();
                
				return true;
            }

            fn_openmodal(data, 'capcha', false);
            
			return true;
        }

        return false;
    }

    // ip form
    $('.nip-form').submit(function () {
        if (!$(this).html5ValidateForm()) {
            return false;
        }
        $(this).ajaxSubmit({
            beforeSubmit: nbeforeSubmit
        });
        document.issParams.currentActiveForm = this.id;
        return false;
    });

    // capcha
    //$(document).on('click', '#ncapcha-submit', function(event){
    $(document).on('click', '#ncapcha-submit', function (event) {
        $('#ncapcha').prepend('<input type="hidden" name="t" value="eb6237r6793v6f" />');
        $('#ncapcha').submit();
        return false;
    });

    //$(document).on('submit', '#ncapcha', function(event){
    $(document).on('submit', '#ncapcha', function (event) {
        document.issParams.currentSortDirection = '';
        document.issParams.currentSortField = '';
        $(this).ajaxSubmit({
            beforeSubmit: nbeforeSubmit
        });
        return false;
    });

    // regular, extended form
    $('#nis-regular, #nis-extended').submit(function () {
        if (!$(this).html5ValidateForm()) {
            return false;
        }
        $(this).ajaxSubmit({
            beforeSubmit: nbeforeSubmit
        });
        document.issParams.currentActiveForm = this.id;
        return false;
    });

    // regions
    /*$('#nregion-all-handler').click(function () {

        $('#nis-regular .region-all, #nis-extended .region-all').attr('value', 1);

        if ($('#nis-extended:visible').length > 0) {
            var form = $('#nis-extended');
        }
        else {
            var form = $('#nis-regular');
        }

        form.ajaxSubmit({
            beforeSubmit: function (formData, jqForm, options) {
                var new_formData = [];
                for (var i = 0; i < formData.length; i++) {
                    var field = formData[i];
                    if (field.name == 'is[region_id][]' || field.name == 'system') {
                        new_formData.push(field);
                    }
                }
                nbeforeSubmit(new_formData, jqForm, options);
            }
        });
        document.issParams.currentActiveForm = form.attr('id');
        return false;
    });*/

    // renew captcha image
    $('#capchaVisual').click(function(){
        $('#capchaVisual').attr("src","/capcha-visual.php?" + new Date().getTime());
    });

    // audiocapcha
    //$(document).on('click', '#ncapchaAudio', function () {
    $(document).on('click', '#ncapchaAudio', function () {
        var action = search_host + '/get_audio_captcha/';
        $.getJSON(action + "?callback=?")
            .done(function (response) {
                var wavUrl = search_host + response.data;
                $('#cpthaudo').remove();
                $('<audio id="cpthaudo"><source src="' + wavUrl + '" type="audio/mpeg"></audio>').appendTo('body');
                $('#cpthaudo').hide();
                $('#cpthaudo')[0].play();
            });
        return false;
    });

    function objToString(o) {
        var s = '{\n';
        for (var p in o)
            s += ' "' + p + '": "' + o[p] + '"\n';
        return s + '}';
    }

});
